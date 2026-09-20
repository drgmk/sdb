from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import numpy as np
from astropy.io import fits
from astropy.table import Table
from astropy.time import Time
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from ..decisions import DecisionContext
from ..dirty import mark_export_dirty
from ..models.identity import Target
from ..models.spectra import (
    SpectralAsset,
    SpectralProduct,
    SpectralProductAssociation,
    SpectralProductAssociationAction,
    SpectralProductContributor,
    SpectralProductContributorAction,
    SpectralProductEligibilityAction,
    SpectralSegment,
    SpectralSegmentContributor,
    SpectralSegmentContributorAction,
    SpectralSegmentEligibilityAction,
)
from ..targets import resolve_target


@dataclass(frozen=True)
class SegmentSummary:
    key: str
    wavelength_min_um: float | None = None
    wavelength_max_um: float | None = None
    point_count: int | None = None
    resolving_power: float | None = None
    aperture: dict[str, object] | None = None
    metadata: dict[str, object] | None = None


@dataclass(frozen=True)
class SpectralInspection:
    """Portable metadata inferred from one supported reduced product."""

    segments: tuple[SegmentSummary, ...]
    provider: str | None = None
    release: str | None = None
    product_key: str | None = None
    source_id: str | None = None
    instrument: str | None = None
    mode: str | None = None
    observation_id: str | None = None
    target_name: str | None = None
    ra_deg: float | None = None
    dec_deg: float | None = None
    observed_at: datetime | None = None
    bibcode: str | None = None
    metadata: dict[str, object] | None = None


@dataclass(frozen=True)
class SpectralImport:
    product_id: int
    asset_id: int
    product_key: str
    sha256: str
    asset_key: str
    segment_keys: tuple[str, ...]


@dataclass(frozen=True)
class _PreviewSpectrum:
    segment_id: str
    wavelength: np.ndarray
    fnujy: np.ndarray
    e_fnujy: np.ndarray


class SpectralService:
    """Manage canonical spectral files and their low-friction current state."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        asset_root: str | Path,
    ):
        self.sessions = session_factory
        self.asset_root = Path(asset_root).expanduser().resolve()

    def import_file(
        self,
        path: str | Path,
        *,
        provider: str,
        release: str,
        product_key: str,
        source_id: str,
        format: str,
        observation_target: str | int,
        contributors: Iterable[str | int],
        actor: str | None,
        reason: str | None = None,
        instrument: str = "unknown",
        mode: str | None = None,
        observation_id: str | None = None,
        target_name: str | None = None,
        ra_deg: float | None = None,
        dec_deg: float | None = None,
        observed_at: datetime | None = None,
        bibcode: str | None = None,
        source_url: str | None = None,
        access_url: str | None = None,
        media_type: str | None = None,
        metadata: dict[str, object] | None = None,
        segments: Iterable[SegmentSummary] | None = None,
    ) -> SpectralImport:
        source = Path(path).expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"spectral file not found: {source}")
        provider = _text(provider, "provider").lower()
        release = _text(release, "release")
        product_key = _text(product_key, "product key")
        source_id = _text(source_id, "source ID")
        format = _text(format, "format").lower()
        if segments is None:
            segment_values = inspect_spectral_file(source, format)
        else:
            segment_values = tuple(segments)
        _validate_segments(segment_values)
        digest = _sha256(source)
        suffix = "".join(source.suffixes[-2:]) or ".dat"
        asset_key = str(
            Path("spectra") / provider / digest[:2] / f"{digest}{suffix}"
        )
        stored = self.asset_root / asset_key
        _copy_verified(source, stored, digest)

        contributor_references = tuple(dict.fromkeys(contributors))
        if not contributor_references:
            raise ValueError("at least one spectral contributor is required")
        with self.sessions.begin() as session:
            observation = _target(session, observation_target)
            contributor_targets = tuple(
                _target(session, reference)
                for reference in contributor_references
            )
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"Imported {provider} spectrum {source_id} for "
                    f"{observation.sdbid}"
                ),
            )
            product = session.scalar(select(SpectralProduct).where(
                SpectralProduct.provider == provider,
                SpectralProduct.release == release,
                SpectralProduct.product_key == product_key,
            ))
            if product is None:
                product = SpectralProduct(
                    provider=provider,
                    release=release,
                    product_key=product_key,
                    source_id=source_id,
                    instrument=instrument,
                    mode=mode,
                    observation_id=observation_id,
                    target_name=target_name,
                    ra_deg=ra_deg,
                    dec_deg=dec_deg,
                    observed_at=observed_at,
                    bibcode=bibcode,
                    source_url=source_url,
                    access_url=access_url,
                    metadata_json=json.dumps(metadata or {}, sort_keys=True),
                    included=True,
                )
                session.add(product)
                session.flush()
            else:
                existing = session.scalar(select(SpectralAsset).where(
                    SpectralAsset.product_id == product.id,
                ))
                if existing is not None and existing.sha256 != digest:
                    raise ValueError(
                        "product key already identifies a different file; "
                        "use a release or product key that names the reduction"
                    )

            asset = session.scalar(select(SpectralAsset).where(
                SpectralAsset.product_id == product.id,
            ))
            if asset is None:
                asset = SpectralAsset(
                    product_id=product.id,
                    format=format,
                    asset_key=asset_key,
                    sha256=digest,
                    byte_size=source.stat().st_size,
                    media_type=media_type,
                    source_url=access_url,
                )
                session.add(asset)
                session.flush()

            existing_segments = {
                row.segment_key: row for row in session.scalars(
                    select(SpectralSegment).where(
                        SpectralSegment.product_id == product.id,
                    )
                )
            }
            for summary in segment_values:
                row = existing_segments.pop(summary.key, None)
                if row is None:
                    row = SpectralSegment(
                        product_id=product.id,
                        segment_key=summary.key,
                    )
                    session.add(row)
                row.wavelength_min_um = summary.wavelength_min_um
                row.wavelength_max_um = summary.wavelength_max_um
                row.point_count = summary.point_count
                row.resolving_power = summary.resolving_power
                row.aperture_json = (
                    None if summary.aperture is None else
                    json.dumps(summary.aperture, sort_keys=True)
                )
                row.metadata_json = json.dumps(
                    summary.metadata or {}, sort_keys=True,
                )
            if existing_segments:
                raise ValueError(
                    "stored product has segments absent from this import: "
                    + ", ".join(sorted(existing_segments))
                )
            self._set_association(
                session, product, observation, decision, method="import",
            )
            self._replace_product_contributors(
                session, product, contributor_targets, decision,
                method="import",
            )
            session.flush()
            if product.provider == "cassis_irs":
                from .spitzer import link_cassis_product_to_spitzer_runs

                link_cassis_product_to_spitzer_runs(session, product)
            for target in {observation, *contributor_targets}:
                mark_export_dirty(
                    session,
                    target.id,
                    source_type="spectral_product",
                    source_id=product.id,
                    reason=f"{provider} spectral product imported",
                )
            result = SpectralImport(
                product_id=product.id,
                asset_id=asset.id,
                product_key=product.product_key,
                sha256=digest,
                asset_key=asset_key,
                segment_keys=tuple(value.key for value in segment_values),
            )
        return result

    def status(self, target_reference: str | int) -> list[dict[str, object]]:
        """Return product and inherited segment state relevant to a target."""
        with self.sessions() as session:
            target = _target(session, target_reference)
            product_ids = set(session.scalars(
                select(SpectralProductAssociation.product_id).where(
                    SpectralProductAssociation.target_id == target.id,
                )
            ))
            product_ids.update(session.scalars(
                select(SpectralProductContributor.product_id).where(
                    SpectralProductContributor.target_id == target.id,
                )
            ))
            result = []
            for product_id in sorted(product_ids):
                product = session.get(SpectralProduct, product_id)
                association = session.execute(
                    select(SpectralProductAssociation, Target)
                    .join(Target, Target.id == SpectralProductAssociation.target_id)
                    .where(SpectralProductAssociation.product_id == product_id)
                ).one_or_none()
                contributors = {
                    target_id: sdbid
                    for target_id, sdbid in session.execute(
                        select(Target.id, Target.sdbid)
                        .join(
                            SpectralProductContributor,
                            SpectralProductContributor.target_id == Target.id,
                        )
                        .where(
                            SpectralProductContributor.product_id == product_id
                        )
                    )
                }
                asset = session.scalar(select(SpectralAsset).where(
                    SpectralAsset.product_id == product_id,
                ))
                segments = []
                for segment in session.scalars(select(SpectralSegment).where(
                    SpectralSegment.product_id == product_id,
                ).order_by(
                    SpectralSegment.wavelength_min_um,
                    SpectralSegment.segment_key,
                )):
                    if segment.contributors_overridden:
                        segment_contributors = list(session.scalars(
                            select(Target.sdbid)
                            .join(
                                SpectralSegmentContributor,
                                SpectralSegmentContributor.target_id == Target.id,
                            )
                            .where(
                                SpectralSegmentContributor.segment_id == segment.id
                            )
                            .order_by(Target.sdbid)
                        ))
                    else:
                        segment_contributors = sorted(contributors.values())
                    segments.append({
                        "id": segment.id,
                        "key": segment.segment_key,
                        "wavelength_min_um": segment.wavelength_min_um,
                        "wavelength_max_um": segment.wavelength_max_um,
                        "point_count": segment.point_count,
                        "resolving_power": segment.resolving_power,
                        "contributors": segment_contributors,
                        "contributors_inherited": not segment.contributors_overridden,
                        "included": (
                            product.included if segment.included_override is None
                            else segment.included_override
                        ),
                        "eligibility_inherited": segment.included_override is None,
                    })
                result.append({
                    "product_id": product.id,
                    "provider": product.provider,
                    "release": product.release,
                    "product_key": product.product_key,
                    "source_id": product.source_id,
                    "instrument": product.instrument,
                    "mode": product.mode,
                    "observation_id": product.observation_id,
                    "target_name": product.target_name,
                    "ra_deg": product.ra_deg,
                    "dec_deg": product.dec_deg,
                    "observed_at": (
                        None if product.observed_at is None
                        else product.observed_at.isoformat()
                    ),
                    "bibcode": product.bibcode,
                    "source_url": product.source_url,
                    "access_url": product.access_url,
                    "observation_target": (
                        None if association is None else association[1].sdbid
                    ),
                    "contributors": sorted(contributors.values()),
                    "included": product.included,
                    "asset": None if asset is None else {
                        "format": asset.format,
                        "asset_key": asset.asset_key,
                        "sha256": asset.sha256,
                        "byte_size": asset.byte_size,
                    },
                    "segments": segments,
                })
            return result

    def count(self, target_reference: str | int) -> int:
        """Count distinct products associated with or contributed by a target."""
        with self.sessions() as session:
            target = _target(session, target_reference)
            product_ids = set(session.scalars(
                select(SpectralProductAssociation.product_id).where(
                    SpectralProductAssociation.target_id == target.id,
                )
            ))
            product_ids.update(session.scalars(
                select(SpectralProductContributor.product_id).where(
                    SpectralProductContributor.target_id == target.id,
                )
            ))
            return len(product_ids)

    def preview_traces(
        self,
        target_reference: str | int,
        *,
        max_points_per_segment: int = 240,
    ) -> dict[str, object]:
        """Return small browser-ready traces for products relevant to a target."""
        if max_points_per_segment < 2:
            raise ValueError("spectral preview needs at least two points per segment")
        traces: list[dict[str, object]] = []
        errors: list[str] = []
        for product in self.status(target_reference):
            asset = product["asset"]
            if asset is None:
                errors.append(f"{product['source_id']}: spectral asset is missing")
                continue
            source = (self.asset_root / str(asset["asset_key"])).resolve()
            try:
                source.relative_to(self.asset_root)
            except ValueError:
                errors.append(f"{product['source_id']}: asset path leaves the asset root")
                continue
            if not source.is_file():
                errors.append(f"{product['source_id']}: spectral asset is unavailable")
                continue
            try:
                observed = _read_preview_spectra(source, str(asset["format"]))
            except Exception as error:
                errors.append(f"{product['source_id']}: {error}")
                continue
            observed_by_segment = {
                str(getattr(value, "segment_id", "spectrum")): value
                for value in observed
            }
            for segment in product["segments"]:
                key = str(segment["key"])
                spectrum = observed_by_segment.get(key)
                if spectrum is None:
                    errors.append(
                        f"{product['source_id']} {key}: segment is absent from asset"
                    )
                    continue
                wavelength = np.asarray(spectrum.wavelength, dtype=float)
                flux = np.asarray(spectrum.fnujy, dtype=float)
                uncertainty = np.asarray(spectrum.e_fnujy, dtype=float)
                usable = (
                    np.isfinite(wavelength)
                    & np.isfinite(flux)
                    & np.isfinite(uncertainty)
                    & (wavelength > 0)
                    & (flux > 0)
                )
                wavelength = wavelength[usable]
                flux = flux[usable]
                uncertainty = uncertainty[usable]
                if not wavelength.size:
                    errors.append(
                        f"{product['source_id']} {key}: no positive finite samples"
                    )
                    continue
                indices = _preview_indices(
                    wavelength.size, max_points_per_segment,
                )
                traces.append({
                    "product_id": product["product_id"],
                    "provider": product["provider"],
                    "source_id": product["source_id"],
                    "segment": key,
                    "contributors": list(segment["contributors"]),
                    "included": bool(segment["included"]),
                    "wavelength_micron": wavelength[indices].tolist(),
                    "flux_jy": flux[indices].tolist(),
                    "error_jy": uncertainty[indices].tolist(),
                    "original_point_count": int(wavelength.size),
                })
        return {"traces": traces, "errors": errors}

    def assign_product(
        self,
        product_id: int,
        observation_target: str | int,
        contributors: Iterable[str | int],
        *,
        actor: str | None,
        reason: str | None = None,
        method: str = "manual",
    ) -> None:
        references = tuple(dict.fromkeys(contributors))
        if not references:
            raise ValueError("at least one spectral contributor is required")
        with self.sessions.begin() as session:
            product = _product(session, product_id)
            observation = _target(session, observation_target)
            targets = tuple(_target(session, value) for value in references)
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"Assigned spectrum {product.source_id} to "
                    f"{observation.sdbid} with contributors "
                    + ", ".join(target.sdbid for target in targets)
                ),
            )
            self._set_association(
                session, product, observation, decision, method=method,
            )
            self._replace_product_contributors(
                session, product, targets, decision, method=method,
            )
            session.flush()
            for target_id in _affected_target_ids(session, product.id):
                mark_export_dirty(
                    session, target_id,
                    source_type="spectral_assignment",
                    source_id=product.id,
                    reason="spectral contributor assignment changed",
                )

    def set_product_included(
        self,
        product_id: int,
        included: bool,
        *,
        actor: str | None,
        reason: str | None = None,
    ) -> None:
        with self.sessions.begin() as session:
            product = _product(session, product_id)
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"{'Included' if included else 'Excluded'} spectrum "
                    f"{product.source_id} from fitting"
                ),
            )
            product.included = included
            action = SpectralProductEligibilityAction(
                product_id=product.id,
                included=included,
                actor=decision.actor,
                reason=decision.reason,
            )
            session.add(action)
            session.flush()
            _mark_product_dirty(session, product.id, "spectral eligibility changed", action.id)

    def set_segment_override(
        self,
        product_id: int,
        segment_key: str,
        *,
        contributors: Iterable[str | int] | None = None,
        included: bool | None = None,
        inherit_contributors: bool = False,
        inherit_eligibility: bool = False,
        actor: str | None,
        reason: str | None = None,
    ) -> None:
        if contributors is not None and inherit_contributors:
            raise ValueError("cannot set contributors and inherit them together")
        with self.sessions.begin() as session:
            product = _product(session, product_id)
            segment = session.scalar(select(SpectralSegment).where(
                SpectralSegment.product_id == product.id,
                SpectralSegment.segment_key == segment_key,
            ))
            if segment is None:
                raise KeyError(f"spectral segment not found: {segment_key}")
            decision = DecisionContext.resolve(
                actor=actor,
                reason=reason,
                suggested_reason=(
                    f"Updated {product.source_id} {segment.segment_key} "
                    "spectral override"
                ),
            )
            if inherit_contributors:
                session.execute(delete(SpectralSegmentContributor).where(
                    SpectralSegmentContributor.segment_id == segment.id,
                ))
                segment.contributors_overridden = False
                session.add(SpectralSegmentContributorAction(
                    segment_id=segment.id,
                    target_id=None,
                    action="inherit",
                    method="manual",
                    actor=decision.actor,
                    reason=decision.reason,
                ))
            elif contributors is not None:
                targets = tuple(
                    _target(session, value)
                    for value in dict.fromkeys(contributors)
                )
                if not targets:
                    raise ValueError("segment contributors cannot be empty")
                old = list(session.scalars(select(SpectralSegmentContributor).where(
                    SpectralSegmentContributor.segment_id == segment.id,
                )))
                for row in old:
                    session.add(SpectralSegmentContributorAction(
                        segment_id=segment.id, target_id=row.target_id,
                        action="unassign", method=row.method,
                        actor=decision.actor, reason=decision.reason,
                    ))
                session.execute(delete(SpectralSegmentContributor).where(
                    SpectralSegmentContributor.segment_id == segment.id,
                ))
                for target in targets:
                    session.add(SpectralSegmentContributor(
                        segment_id=segment.id,
                        target_id=target.id,
                        method="manual",
                    ))
                    session.add(SpectralSegmentContributorAction(
                        segment_id=segment.id, target_id=target.id,
                        action="assign", method="manual",
                        actor=decision.actor, reason=decision.reason,
                    ))
                segment.contributors_overridden = True
            if included is not None or inherit_eligibility:
                segment.included_override = (
                    None if inherit_eligibility else included
                )
                session.add(SpectralSegmentEligibilityAction(
                    segment_id=segment.id,
                    included=segment.included_override,
                    actor=decision.actor,
                    reason=decision.reason,
                ))
            session.flush()
            _mark_product_dirty(
                session, product.id, "spectral segment override changed", segment.id,
            )

    @staticmethod
    def _set_association(session, product, target, decision, *, method):
        current = session.scalar(select(SpectralProductAssociation).where(
            SpectralProductAssociation.product_id == product.id,
        ))
        if current is not None and current.target_id != target.id:
            session.add(SpectralProductAssociationAction(
                product_id=product.id, target_id=current.target_id,
                action="unassign", method=current.method,
                actor=decision.actor, reason=decision.reason,
            ))
            session.delete(current)
            session.flush()
            current = None
        if current is None:
            session.add(SpectralProductAssociation(
                product_id=product.id,
                target_id=target.id,
                method=method,
                note=decision.reason,
            ))
        else:
            current.method = method
            current.note = decision.reason
        session.add(SpectralProductAssociationAction(
            product_id=product.id, target_id=target.id,
            action="assign", method=method,
            actor=decision.actor, reason=decision.reason,
        ))

    @staticmethod
    def _replace_product_contributors(
        session, product, targets, decision, *, method,
    ):
        old = list(session.scalars(select(SpectralProductContributor).where(
            SpectralProductContributor.product_id == product.id,
        )))
        wanted = {target.id for target in targets}
        for row in old:
            if row.target_id in wanted:
                wanted.remove(row.target_id)
                continue
            session.add(SpectralProductContributorAction(
                product_id=product.id, target_id=row.target_id,
                action="unassign", method=row.method,
                actor=decision.actor, reason=decision.reason,
            ))
            session.delete(row)
        for target in targets:
            if target.id not in wanted:
                continue
            session.add(SpectralProductContributor(
                product_id=product.id, target_id=target.id, method=method,
            ))
            session.add(SpectralProductContributorAction(
                product_id=product.id, target_id=target.id,
                action="assign", method=method,
                actor=decision.actor, reason=decision.reason,
            ))


def inspect_spectral_file(path: Path, format: str) -> tuple[SegmentSummary, ...]:
    """Read only enough of a supported asset to index its fit segments."""
    return inspect_spectral_asset(path, format).segments


def inspect_spectral_asset(path: str | Path, format: str) -> SpectralInspection:
    """Inspect segments and infer provider metadata where the format permits."""
    path = Path(path).expanduser().resolve()
    format = _text(format, "format").lower()
    if format in {"cassis-irs", "cassis_irs", "irsstare"}:
        return _inspect_cassis_asset(path)
    if format == "csv":
        values = np.genfromtxt(path, delimiter=",", comments="#")
        if values.ndim != 2 or values.shape[1] < 3:
            raise ValueError("spectral CSV needs wavelength, flux, and uncertainty columns")
        usable = np.all(np.isfinite(values[:, :3]), axis=1)
        return SpectralInspection(
            segments=(_summary("spectrum", values[usable, 0], None),),
        )
    raise ValueError(
        f"automatic inspection is not available for spectral format {format!r}; "
        "provide segment summaries"
    )


def _inspect_cassis_asset(path: Path) -> SpectralInspection:
    table, header = _cassis_table(path)
    names = set(table.colnames)
    if {"wavelength", "module", "flux", "error (RMS+SYS)"} <= names:
        labels = np.array(["SL1", "SL2", "LL1", "LL2"])
        result = []
        for module in np.unique(table["module"]).astype(int):
            if module < 0 or module >= len(labels):
                raise ValueError(f"unknown CASSIS low-resolution module {module}")
            use = (
                (np.asarray(table["module"]) == module)
                & np.isfinite(table["wavelength"])
                & np.isfinite(table["flux"])
                & np.isfinite(table["error (RMS+SYS)"])
            )
            if np.any(use):
                result.append(_summary(
                    str(labels[module]),
                    np.asarray(table["wavelength"])[use],
                    100.0,
                ))
    elif {"wavelength", "flux", "flux_error"} <= names:
        result = []
        wave = np.asarray(table["wavelength"])
        for label, use in (
            ("SH", wave < 19.475), ("LH", wave > 19.475),
        ):
            use &= (
                np.isfinite(wave)
                & np.isfinite(table["flux"])
                & np.isfinite(table["flux_error"])
                & (np.asarray(table["flux"]) > 0)
                & (np.asarray(table["flux_error"]) > 0)
            )
            if np.any(use):
                result.append(_summary(label, wave[use], 600.0))
    else:
        raise ValueError(
            "FITS file does not have recognized CASSIS low- or high-resolution columns"
        )
    if not result:
        raise ValueError("CASSIS product contains no usable spectral segments")
    aor = str(header.get("AORKEY") or "").strip() or None
    cassis_version = str(header.get("CASVE") or "").strip() or None
    low_resolution = any(value.key.startswith(("SL", "LL")) for value in result)
    observed_at = None
    if header.get("MJD_OBS") is not None:
        observed_at = Time(
            float(header["MJD_OBS"]), format="mjd", scale="utc"
        ).to_datetime(timezone=timezone.utc)
    metadata = {
        key.lower(): header[key]
        for key in (
            "TELESCOP", "INSTRUME", "CREATOR", "CAL_SET", "AOT_TYPE",
            "AORLABEL", "PROGID", "PROCYCL", "CAMPAIGN", "OBJECT",
            "OBJTYPE", "PA", "PA_SLT", "PA_FOV", "RA_RQST", "DEC_RQST",
            "RA_SLT", "DEC_SLT", "EXTENT", "DETLVL", "RESOLV1",
            "RESOLV2",
        )
        if header.get(key) is not None
    }
    product_key = None if aor is None else f"{aor}:{path.stem}"
    return SpectralInspection(
        segments=tuple(sorted(
            result, key=lambda row: row.wavelength_min_um or 0.0,
        )),
        provider="cassis_irs",
        release=None if cassis_version is None else f"CASSIS {cassis_version}",
        product_key=product_key,
        source_id=aor or path.stem,
        instrument="Spitzer IRS",
        mode="low-resolution" if low_resolution else "high-resolution",
        observation_id=aor,
        target_name=(
            str(header["OBJECT"]).strip() if header.get("OBJECT") else None
        ),
        ra_deg=_optional_float(header.get("RA_AVG", header.get("RA_RQST"))),
        dec_deg=_optional_float(header.get("DEC_AVG", header.get("DEC_RQST"))),
        observed_at=observed_at,
        bibcode=(
            "2011ApJS..196....8L" if low_resolution
            else "2015ApJS..218...21L"
        ),
        metadata=metadata,
    )


def _summary(key, wavelengths, resolving_power):
    values = np.unique(np.asarray(wavelengths, dtype=float))
    return SegmentSummary(
        key=key,
        wavelength_min_um=float(np.min(values)),
        wavelength_max_um=float(np.max(values)),
        point_count=int(values.size),
        resolving_power=resolving_power,
    )


def _read_preview_spectra(path: Path, format: str):
    if format in {"cassis-irs", "cassis_irs", "irsstare"}:
        table, header = _cassis_table(path)
        names = set(table.colnames)
        result = []
        if {"wavelength", "module", "flux", "error (RMS+SYS)"} <= names:
            from astropy import units as u

            labels = np.array(["SL1", "SL2", "LL1", "LL2"])
            scale = u.Unit(str(header.get("BUNIT") or "Jy")).to("Jy")
            for module in np.unique(table["module"]).astype(int):
                if module < 0 or module >= len(labels):
                    continue
                use = (
                    (np.asarray(table["module"]) == module)
                    & np.isfinite(table["wavelength"])
                    & np.isfinite(table["flux"])
                    & np.isfinite(table["error (RMS+SYS)"])
                )
                if np.any(use):
                    result.append(_preview_spectrum(
                        str(labels[module]),
                        np.asarray(table["wavelength"])[use],
                        np.asarray(table["flux"])[use] * scale,
                        np.asarray(table["error (RMS+SYS)"])[use] * scale,
                    ))
        elif {"wavelength", "flux", "flux_error"} <= names:
            wave = np.asarray(table["wavelength"])
            flux = np.asarray(table["flux"])
            error = np.asarray(table["flux_error"])
            finite = (
                np.isfinite(wave) & np.isfinite(flux) & np.isfinite(error)
                & (flux > 0) & (error > 0)
            )
            for label, module_use in (
                ("SH", wave < 19.475), ("LH", wave > 19.475),
            ):
                use = finite & module_use
                if np.any(use):
                    result.append(_preview_spectrum(
                        label, wave[use], flux[use], error[use],
                    ))
        if not result:
            raise ValueError("CASSIS asset has no previewable segments")
        return tuple(result)
    if format == "csv":
        values = np.genfromtxt(path, delimiter=",", comments="#")
        if values.ndim != 2 or values.shape[1] < 3:
            raise ValueError("spectral CSV needs three columns")
        return (_preview_spectrum(
            "spectrum", values[:, 0], values[:, 1], values[:, 2],
        ),)

    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        from sdf.spectrum import ObsSpectrum

    values = ObsSpectrum.read_file_of_type(
        os.fspath(path), format, module_split=True,
    )
    if not values:
        raise ValueError(f"SDF did not read any {format} segments")
    return values


def _cassis_table(path: Path) -> tuple[Table, fits.Header]:
    with fits.open(path, memmap=False) as hdus:
        data = hdus[0].data
        header = hdus[0].header.copy()
        if data is None:
            raise ValueError("CASSIS FITS file has no primary data")
        table = Table(data)
    definitions = header.get("COL*DEF", [])
    for index, name in enumerate(table.colnames):
        if index < len(definitions):
            table[name].name = definitions[index]
    return table, header


def _preview_spectrum(
    segment_id: str,
    wavelength,
    flux,
    uncertainty,
) -> _PreviewSpectrum:
    wavelength = np.asarray(wavelength, dtype=float)
    flux = np.asarray(flux, dtype=float)
    uncertainty = np.asarray(uncertainty, dtype=float)
    finite = (
        np.isfinite(wavelength)
        & np.isfinite(flux)
        & np.isfinite(uncertainty)
    )
    wavelength = wavelength[finite]
    flux = flux[finite]
    uncertainty = uncertainty[finite]
    _, indices = np.unique(wavelength, return_index=True)
    return _PreviewSpectrum(
        segment_id=segment_id,
        wavelength=wavelength[indices],
        fnujy=flux[indices],
        e_fnujy=uncertainty[indices],
    )


def _preview_indices(point_count: int, maximum: int) -> np.ndarray:
    if point_count <= maximum:
        return np.arange(point_count)
    return np.unique(np.linspace(0, point_count - 1, maximum).astype(int))


def _validate_segments(segments):
    if not segments:
        raise ValueError("spectral product has no usable segments")
    keys = []
    for value in segments:
        if not isinstance(value, SegmentSummary):
            raise TypeError("segments must contain SegmentSummary values")
        keys.append(_text(value.key, "segment key"))
        if value.point_count is not None and value.point_count < 1:
            raise ValueError("spectral segment point count must be positive")
        if (
            value.wavelength_min_um is not None
            and value.wavelength_max_um is not None
            and value.wavelength_min_um >= value.wavelength_max_um
        ):
            raise ValueError("spectral segment wavelength bounds are reversed")
    if len(set(keys)) != len(keys):
        raise ValueError("spectral segment keys must be unique")


def _copy_verified(source: Path, destination: Path, expected: str) -> None:
    if destination.is_file():
        if _sha256(destination) != expected:
            raise ValueError(f"asset-store checksum mismatch: {destination}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp",
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copyfile(source, temporary)
        if _sha256(temporary) != expected:
            raise ValueError("spectral file changed while it was being copied")
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is required")
    return value.strip()


def _optional_float(value):
    return None if value is None else float(value)


def _target(session, reference) -> Target:
    value = resolve_target(session, reference)
    if value is None:
        raise KeyError(f"target not found: {reference}")
    return value


def _product(session, product_id) -> SpectralProduct:
    value = session.get(SpectralProduct, product_id)
    if value is None:
        raise KeyError(f"spectral product not found: {product_id}")
    return value


def _affected_target_ids(session, product_id):
    values = set(session.scalars(select(SpectralProductContributor.target_id).where(
        SpectralProductContributor.product_id == product_id,
    )))
    association = session.scalar(select(SpectralProductAssociation.target_id).where(
        SpectralProductAssociation.product_id == product_id,
    ))
    if association is not None:
        values.add(association)
    return values


def _mark_product_dirty(session, product_id, reason, source_id):
    for target_id in _affected_target_ids(session, product_id):
        mark_export_dirty(
            session, target_id,
            source_type="spectral_product",
            source_id=source_id,
            reason=reason,
        )
