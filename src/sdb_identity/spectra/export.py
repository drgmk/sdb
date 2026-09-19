from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.identity import Target
from ..models.spectra import (
    SpectralAsset,
    SpectralProduct,
    SpectralProductAssociation,
    SpectralProductContributor,
    SpectralSegment,
    SpectralSegmentContributor,
)


class _IndentedSafeDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


@dataclass(frozen=True)
class ExportedSpectra:
    path: str
    sha256: str
    product_count: int
    files: tuple[str, ...]


def export_package_spectra(
    session: Session,
    package_dir: str | Path,
    model_sdbids: tuple[str, ...],
    *,
    asset_root: str | Path | None,
) -> ExportedSpectra | None:
    """Reconcile one package's optional portable spectral inputs."""
    package_dir = Path(package_dir)
    target_rows = list(session.execute(select(Target.id, Target.sdbid).where(
        Target.sdbid.in_(model_sdbids),
    )))
    target_ids = {row.id for row in target_rows}
    sdbid_by_id = {row.id: row.sdbid for row in target_rows}
    if len(target_ids) != len(model_sdbids):
        raise ValueError("fit package contains an unknown spectral contributor")

    candidate_ids = set(session.scalars(
        select(SpectralProductContributor.product_id).where(
            SpectralProductContributor.target_id.in_(target_ids)
        )
    ))
    rows = []
    for product_id in sorted(candidate_ids):
        product = session.get(SpectralProduct, product_id)
        if not product.included:
            continue
        contributor_ids = set(session.scalars(
            select(SpectralProductContributor.target_id).where(
                SpectralProductContributor.product_id == product.id,
            )
        ))
        if not contributor_ids or not contributor_ids <= target_ids:
            continue
        association = session.scalar(select(SpectralProductAssociation).where(
            SpectralProductAssociation.product_id == product.id,
        ))
        if association is None:
            continue
        asset = session.scalar(select(SpectralAsset).where(
            SpectralAsset.product_id == product.id,
        ))
        if asset is None:
            raise ValueError(
                f"included spectrum {product.source_id} has no validated asset"
            )
        segments = list(session.scalars(select(SpectralSegment).where(
            SpectralSegment.product_id == product.id,
        ).order_by(SpectralSegment.wavelength_min_um, SpectralSegment.segment_key)))
        overrides = {}
        for segment in segments:
            override = {}
            if segment.contributors_overridden:
                segment_target_ids = tuple(session.scalars(
                    select(SpectralSegmentContributor.target_id).where(
                        SpectralSegmentContributor.segment_id == segment.id,
                    ).order_by(SpectralSegmentContributor.target_id)
                ))
                if not segment_target_ids:
                    raise ValueError(
                        f"segment {product.source_id}:{segment.segment_key} "
                        "has an empty contributor override"
                    )
                if not set(segment_target_ids) <= target_ids:
                    raise ValueError(
                        f"segment {product.source_id}:{segment.segment_key} "
                        "refers to a contributor outside its fitting package"
                    )
                override["contributors"] = [
                    sdbid_by_id[value] for value in segment_target_ids
                ]
            if segment.included_override is not None:
                override["include"] = segment.included_override
            if override:
                overrides[segment.segment_key] = override
        rows.append((
            product,
            asset,
            [sdbid_by_id[value] for value in sorted(contributor_ids)],
            overrides,
        ))

    manifest_path = package_dir / "spectra.yml"
    spectra_dir = package_dir / "spectra"
    if not rows:
        manifest_path.unlink(missing_ok=True)
        if spectra_dir.is_dir():
            for path in spectra_dir.iterdir():
                if path.is_file():
                    path.unlink()
            try:
                spectra_dir.rmdir()
            except OSError:
                pass
        return None
    if asset_root is None:
        raise ValueError(
            "fit package contains spectra but no asset root is configured; "
            "set assets.root or SDB_ASSET_ROOT"
        )
    asset_root = Path(asset_root).expanduser().resolve()
    spectra_dir.mkdir(parents=True, exist_ok=True)
    definitions = []
    expected_names = set()
    for product, asset, contributors, overrides in rows:
        source = (asset_root / asset.asset_key).resolve()
        try:
            source.relative_to(asset_root)
        except ValueError as error:
            raise ValueError(
                f"spectral asset escapes configured root: {asset.asset_key}"
            ) from error
        if not source.is_file() or _sha256(source) != asset.sha256:
            raise ValueError(
                f"spectral asset is missing or corrupt: {asset.asset_key}"
            )
        suffix = "".join(source.suffixes[-2:]) or ".dat"
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", product.source_id).strip("-")
        filename = f"{stem or 'spectrum'}-{asset.sha256[:10]}{suffix}"
        destination = spectra_dir / filename
        _link_or_copy(source, destination, asset.sha256)
        expected_names.add(filename)
        definition = {
            "id": f"{product.provider}:{product.release}:{product.product_key}",
            "file": f"spectra/{filename}",
            "format": asset.format,
            "contributors": contributors,
            "sha256": asset.sha256,
        }
        if overrides:
            definition["segment_overrides"] = overrides
        definitions.append(definition)
    for stale in spectra_dir.iterdir():
        if stale.is_file() and stale.name not in expected_names:
            stale.unlink()
    payload = {"version": 1, "spectra": definitions}
    _write_yaml_atomic(manifest_path, payload)
    return ExportedSpectra(
        path=manifest_path.name,
        sha256=_sha256(manifest_path),
        product_count=len(definitions),
        files=tuple(sorted(f"spectra/{name}" for name in expected_names)),
    )


def _link_or_copy(source: Path, destination: Path, expected: str) -> None:
    if destination.is_file() and _sha256(destination) == expected:
        return
    descriptor, name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=".tmp",
    )
    os.close(descriptor)
    temporary = Path(name)
    temporary.unlink()
    try:
        try:
            os.link(source, temporary)
        except OSError:
            shutil.copyfile(source, temporary)
        if _sha256(temporary) != expected:
            raise ValueError(f"spectral asset changed during export: {source}")
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _write_yaml_atomic(path: Path, payload: dict[str, object]) -> None:
    descriptor, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
    )
    os.close(descriptor)
    temporary = Path(name)
    try:
        temporary.write_text(
            yaml.dump(
                payload,
                Dumper=_IndentedSafeDumper,
                sort_keys=False,
                default_flow_style=False,
            ),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
