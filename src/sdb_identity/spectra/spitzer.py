"""Local Spitzer IRS observation-log index and motion-aware lookup."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from astropy.time import Time
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from ..astrometry import angular_separation_arcsec, propagate_to_epoch
from ..models.identity import AstrometricSolution, Target
from ..models.spectra import (
    SpectralObservationIndex,
    SpectralProduct,
    SpectrumRun,
    SpectrumRunObservation,
    SpectrumRunProduct,
)
from ..providers import Astrometry
from ..progress import NULL_PROGRESS, ProgressReporter
from ..targets import resolve_target


SPITZER_OBSLOG_URL = (
    "https://irsa.ipac.caltech.edu/data/SPITZER/docs/files/spitzer/"
    "spitzer_obslog.txt"
)
SPITZER_SHA_AOR_URL = (
    "https://sha.ipac.caltech.edu/applications/Spitzer/SHA/"
    "?api=search&searchoption=AORKEY&aorKey={aor_key}"
    "&selectProducts=levelAor,level2,level1,levelssc&execute=true"
)


@dataclass(frozen=True)
class SpitzerObservation:
    aor_key: int
    target_name: str
    ra_deg: float
    dec_deg: float
    observed_at: datetime
    observer: str
    program_name: str
    program_id: int
    duration_minutes: float
    aor_label: str | None


@dataclass(frozen=True)
class SpitzerLogRead:
    observations: tuple[SpitzerObservation, ...]
    irsstare_lines: int
    skipped_lines: int
    duplicate_aors: int


@dataclass(frozen=True)
class SpitzerIndexSummary:
    provider: str
    release: str
    source_sha256: str
    parsed_count: int
    skipped_count: int
    duplicate_count: int
    inserted_count: int
    updated_count: int
    deactivated_count: int


@dataclass(frozen=True)
class SpitzerObservationMatch:
    observation_index_id: int
    release: str
    aor_key: int
    target_name: str
    separation_arcsec: float
    ra_deg: float
    dec_deg: float
    target_ra_deg: float
    target_dec_deg: float
    observed_at: str
    program_id: int | None
    aor_label: str | None
    archive_url: str


@dataclass(frozen=True)
class SpitzerDiscovery:
    run_id: int
    status: str
    candidate_count: int
    linked_product_count: int
    observations: tuple[SpitzerObservationMatch, ...]


@dataclass(frozen=True)
class SpitzerTargetDiscovery:
    target: str
    discovery: SpitzerDiscovery


@dataclass(frozen=True)
class _SpitzerIndexState:
    release: str
    first_epoch: float
    last_epoch: float


def read_spitzer_observation_log(path: str | Path) -> SpitzerLogRead:
    """Parse fixed-width mission logs, retaining positioned IRS staring AORs."""
    observations: dict[int, SpitzerObservation] = {}
    irsstare_lines = 0
    skipped_lines = 0
    duplicate_aors = 0
    with Path(path).expanduser().open(encoding="latin-1") as handle:
        for line in handle:
            if " irsstare " not in line:
                continue
            # Mission log data rows are 187-character fixed-width records.
            # Shorter explanatory header lines also mention ``irsstare``.
            if len(line.rstrip("\r\n")) < 146:
                continue
            irsstare_lines += 1
            try:
                observation = _parse_spitzer_observation(line)
            except (TypeError, ValueError):
                skipped_lines += 1
                continue
            aor_key = observation.aor_key
            if aor_key in observations:
                duplicate_aors += 1
            observations[aor_key] = observation
    return SpitzerLogRead(
        observations=tuple(observations[key] for key in sorted(observations)),
        irsstare_lines=irsstare_lines,
        skipped_lines=skipped_lines,
        duplicate_aors=duplicate_aors,
    )


def index_spitzer_observation_log(
    session_factory: sessionmaker[Session],
    path: str | Path,
    *,
    release: str = "mission-final",
    source_url: str = SPITZER_OBSLOG_URL,
) -> SpitzerIndexSummary:
    """Replace one release of the local Spitzer IRS staring observation index."""
    if not release.strip():
        raise ValueError("Spitzer observation index release cannot be empty")
    source = Path(path).expanduser()
    source_sha256 = _sha256(source)
    parsed = read_spitzer_observation_log(source)
    if not parsed.observations:
        raise ValueError("Spitzer observation log contains no positioned irsstare rows")
    provider = "spitzer_irs_obslog"
    incoming = {str(row.aor_key): row for row in parsed.observations}
    inserted = 0
    updated = 0
    deactivated = 0
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        provider_rows = list(session.scalars(
            select(SpectralObservationIndex).where(
                SpectralObservationIndex.provider == provider,
            )
        ))
        existing = {
            row.observation_key: row for row in provider_rows
            if row.release == release
        }
        for observation_key, observation in incoming.items():
            row = existing.get(observation_key)
            if row is None:
                row = SpectralObservationIndex(
                    provider=provider,
                    release=release,
                    observation_key=observation_key,
                    instrument="Spitzer IRS",
                    mode="staring",
                    ra_deg=observation.ra_deg,
                    dec_deg=observation.dec_deg,
                    source_sha256=source_sha256,
                )
                session.add(row)
                inserted += 1
            else:
                updated += 1
            row.target_name = observation.target_name
            row.ra_deg = observation.ra_deg
            row.dec_deg = observation.dec_deg
            row.observed_at = observation.observed_at
            row.source_url = source_url
            row.source_sha256 = source_sha256
            row.metadata_json = json.dumps({
                "observer": observation.observer,
                "program_name": observation.program_name,
                "program_id": observation.program_id,
                "duration_minutes": observation.duration_minutes,
                "aor_label": observation.aor_label,
            }, sort_keys=True)
            row.active = True
            row.indexed_at = now
        for row in provider_rows:
            if (
                row.release != release
                or row.observation_key not in incoming
            ) and row.active:
                row.active = False
                deactivated += 1
    return SpitzerIndexSummary(
        provider=provider,
        release=release,
        source_sha256=source_sha256,
        parsed_count=len(parsed.observations),
        skipped_count=parsed.skipped_lines,
        duplicate_count=parsed.duplicate_aors,
        inserted_count=inserted,
        updated_count=updated,
        deactivated_count=deactivated,
    )


def search_spitzer_observations(
    session_factory: sessionmaker[Session],
    target_reference: str | int,
    *,
    radius_arcsec: float = 6.0,
) -> tuple[SpitzerObservationMatch, ...]:
    """Find indexed IRS staring AORs around a target at each observing epoch."""
    if radius_arcsec <= 0:
        raise ValueError("Spitzer search radius must be positive")
    with session_factory() as session:
        target = resolve_target(session, target_reference)
        if target is None:
            raise KeyError(f"target not found: {target_reference}")
        index_state = _spitzer_index_state(session, required=False)
        if index_state is None:
            return ()
        return _search_spitzer_session(
            session,
            _target_astrometry(session, target),
            index_state,
            radius_arcsec,
        )


def _search_spitzer_session(
    session: Session,
    native: Astrometry,
    index_state: _SpitzerIndexState,
    radius_arcsec: float,
) -> tuple[SpitzerObservationMatch, ...]:
    if native.proper_motion_available:
        years = max(
            abs(index_state.first_epoch - native.epoch),
            abs(index_state.last_epoch - native.epoch),
        )
        # Proper-motion components are the tangent-plane angular rate. Their
        # norm times elapsed years is a conservative spherical track bound;
        # exact Astropy propagation is retained for the few spatial candidates.
        track_margin = math.hypot(
            native.pm_ra_cosdec_masyr or 0.0,
            native.pm_dec_masyr or 0.0,
        ) * years / 1000.0 * 1.001 + 1e-6
    else:
        track_margin = 0.0
    margin_deg = (track_margin + radius_arcsec) / 3600.0
    cos_dec = max(abs(math.cos(math.radians(native.dec_deg))), 0.01)
    ra_delta = func.abs(SpectralObservationIndex.ra_deg - native.ra_deg)
    wrapped_ra_delta = func.min(ra_delta, 360.0 - ra_delta)
    candidates = list(session.scalars(
        select(SpectralObservationIndex).where(
            SpectralObservationIndex.provider == "spitzer_irs_obslog",
            SpectralObservationIndex.release == index_state.release,
            SpectralObservationIndex.active.is_(True),
            SpectralObservationIndex.dec_deg.between(
                native.dec_deg - margin_deg,
                native.dec_deg + margin_deg,
            ),
            wrapped_ra_delta <= margin_deg / cos_dec,
        )
    ))

    matches: list[SpitzerObservationMatch] = []
    for row in candidates:
        if row.observed_at is None:
            epoch = 2006.5
        else:
            epoch = float(Time(row.observed_at, scale="utc").jyear)
        moved = propagate_to_epoch(native, epoch)
        separation = angular_separation_arcsec(
            moved,
            Astrometry(row.ra_deg, row.dec_deg, epoch, source=row.provider),
            epoch=epoch,
        )
        if separation > radius_arcsec:
            continue
        metadata = json.loads(row.metadata_json or "{}")
        matches.append(SpitzerObservationMatch(
            observation_index_id=row.id,
            release=row.release,
            aor_key=int(row.observation_key),
            target_name=row.target_name or row.observation_key,
            separation_arcsec=separation,
            ra_deg=row.ra_deg,
            dec_deg=row.dec_deg,
            target_ra_deg=moved.ra_deg,
            target_dec_deg=moved.dec_deg,
            observed_at=(
                "" if row.observed_at is None else row.observed_at.isoformat()
            ),
            program_id=metadata.get("program_id"),
            aor_label=metadata.get("aor_label"),
            archive_url=SPITZER_SHA_AOR_URL.format(aor_key=row.observation_key),
        ))
    return tuple(sorted(
        matches, key=lambda value: (value.separation_arcsec, value.aor_key),
    ))


def discover_spitzer_observations(
    session_factory: sessionmaker[Session],
    target_reference: str | int,
    *,
    radius_arcsec: float = 6.0,
) -> SpitzerDiscovery:
    """Persist one motion-aware local observation search and its encounters."""
    if radius_arcsec <= 0:
        raise ValueError("Spitzer search radius must be positive")
    with session_factory.begin() as session:
        target = resolve_target(session, target_reference)
        if target is None:
            raise KeyError(f"target not found: {target_reference}")
        index_state = _spitzer_index_state(session, required=True)
        assert index_state is not None
        matches = _search_spitzer_session(
            session,
            _target_astrometry(session, target),
            index_state,
            radius_arcsec,
        )
        return _persist_spitzer_discovery(
            session, target, matches, index_state, radius_arcsec,
        )


def discover_spitzer_targets(
    session_factory: sessionmaker[Session],
    target_sdbids: tuple[str, ...] | list[str],
    *,
    radius_arcsec: float = 6.0,
    reporter: ProgressReporter = NULL_PROGRESS,
) -> tuple[SpitzerTargetDiscovery, ...]:
    """Retain Spitzer searches for a target selection in one transaction."""
    if radius_arcsec <= 0:
        raise ValueError("Spitzer search radius must be positive")
    references = tuple(dict.fromkeys(target_sdbids))
    if not references:
        return ()
    with session_factory.begin() as session:
        index_state = _spitzer_index_state(session, required=True)
        assert index_state is not None
        rows = list(session.scalars(select(Target).where(
            Target.sdbid.in_(references),
        )))
        by_sdbid = {row.sdbid: row for row in rows}
        missing = [value for value in references if value not in by_sdbid]
        if missing:
            raise KeyError(f"target not found: {missing[0]}")
        solution_ids = {
            row.canonical_astrometry_id for row in rows
            if row.canonical_astrometry_id is not None
        }
        solutions = {
            row.id: row for row in session.scalars(
                select(AstrometricSolution).where(
                    AstrometricSolution.id.in_(solution_ids),
                )
            )
        } if solution_ids else {}
        session.execute(update(SpectrumRun).where(
            SpectrumRun.target_id.in_([row.id for row in rows]),
            SpectrumRun.provider == "spitzer_irs_obslog",
            SpectrumRun.is_current.is_(True),
        ).values(is_current=False))
        results = []
        for sdbid in reporter.iter(
            references,
            desc="Spitzer discovery",
            total=len(references),
            unit="target",
        ):
            target = by_sdbid[sdbid]
            native = _target_astrometry(
                session, target, solutions.get(target.canonical_astrometry_id),
            )
            matches = _search_spitzer_session(
                session, native, index_state, radius_arcsec,
            )
            results.append(SpitzerTargetDiscovery(
                target=sdbid,
                discovery=_persist_spitzer_discovery(
                    session,
                    target,
                    matches,
                    index_state,
                    radius_arcsec,
                    deactivate_current=False,
                ),
            ))
        return tuple(results)


def _persist_spitzer_discovery(
    session: Session,
    target: Target,
    matches: tuple[SpitzerObservationMatch, ...],
    index_state: _SpitzerIndexState,
    radius_arcsec: float,
    *,
    deactivate_current: bool = True,
) -> SpitzerDiscovery:
    if deactivate_current:
        session.execute(update(SpectrumRun).where(
            SpectrumRun.target_id == target.id,
            SpectrumRun.provider == "spitzer_irs_obslog",
            SpectrumRun.is_current.is_(True),
        ).values(is_current=False))
    run = SpectrumRun(
        target_id=target.id,
        provider="spitzer_irs_obslog",
        release=index_state.release,
        status="matched" if matches else "no_match",
        is_current=True,
        query_ra_deg=target.ra2000_deg,
        query_dec_deg=target.dec2000_deg,
        query_epoch=2000.0,
        query_radius_arcsec=radius_arcsec,
        product_count=0,
        request_json=json.dumps({
            "algorithm": "motion_aware_observation_epoch",
            "index_provider": "spitzer_irs_obslog",
            "index_release": index_state.release,
        }, sort_keys=True),
        completed_at=datetime.now(timezone.utc),
    )
    session.add(run)
    session.flush()
    for match in matches:
        session.add(SpectrumRunObservation(
            run_id=run.id,
            observation_index_id=match.observation_index_id,
            separation_arcsec=match.separation_arcsec,
            payload_json=json.dumps(asdict(match), sort_keys=True),
        ))
    session.flush()
    observation_keys = {str(match.aor_key) for match in matches}
    products = list(session.scalars(select(SpectralProduct).where(
        SpectralProduct.provider == "cassis_irs",
        or_(
            SpectralProduct.observation_id.in_(observation_keys),
            SpectralProduct.source_id.in_(observation_keys),
        ),
    ))) if observation_keys else []
    for product in products:
        link_cassis_product_to_spitzer_runs(session, product)
    if products:
        run.product_count = _run_product_count(session, run.id)
    return SpitzerDiscovery(
        run_id=run.id,
        status=run.status,
        candidate_count=len(matches),
        linked_product_count=run.product_count,
        observations=matches,
    )


def _spitzer_index_state(
    session: Session,
    *,
    required: bool,
) -> _SpitzerIndexState | None:
    rows = session.execute(select(
        SpectralObservationIndex.release,
        func.min(SpectralObservationIndex.observed_at),
        func.max(SpectralObservationIndex.observed_at),
    ).where(
        SpectralObservationIndex.provider == "spitzer_irs_obslog",
        SpectralObservationIndex.active.is_(True),
    ).group_by(SpectralObservationIndex.release)).all()
    if not rows:
        if required:
            raise ValueError(
                "Spitzer observation index is empty; run spectra "
                "index-spitzer first"
            )
        return None
    if len(rows) != 1:
        raise ValueError("Spitzer observation index has multiple active releases")
    release, date_min, date_max = rows[0]
    if date_min is None or date_max is None:
        if required:
            raise ValueError("Spitzer observation index has no observation dates")
        return None
    return _SpitzerIndexState(
        release,
        float(Time(date_min, scale="utc").jyear),
        float(Time(date_max, scale="utc").jyear),
    )


def _target_astrometry(
    session: Session,
    target: Target,
    solution: AstrometricSolution | None = None,
) -> Astrometry:
    if solution is None and target.canonical_astrometry_id is not None:
        solution = session.get(AstrometricSolution, target.canonical_astrometry_id)
    if solution is None:
        return Astrometry(
            target.ra2000_deg, target.dec2000_deg, 2000.0, source="target",
        )
    return Astrometry(
        solution.ra_deg,
        solution.dec_deg,
        solution.epoch,
        solution.pm_ra_cosdec_masyr,
        solution.pm_dec_masyr,
        source=solution.source,
        source_id=solution.source_id,
    )


def link_cassis_product_to_spitzer_runs(
    session: Session,
    product: SpectralProduct,
) -> int:
    """Link a real CASSIS product to every run that encountered its AOR."""
    if product.provider != "cassis_irs":
        return 0
    observation_key = str(product.observation_id or product.source_id or "").strip()
    if not observation_key:
        return 0
    observation_ids = set(session.scalars(select(
        SpectralObservationIndex.id,
    ).where(
        SpectralObservationIndex.provider == "spitzer_irs_obslog",
        SpectralObservationIndex.observation_key == observation_key,
    )))
    if not observation_ids:
        return 0
    encounters = list(session.scalars(select(SpectrumRunObservation).where(
        SpectrumRunObservation.observation_index_id.in_(observation_ids),
    )))
    linked = 0
    for encounter in encounters:
        existing = session.scalar(select(SpectrumRunProduct.id).where(
            SpectrumRunProduct.run_id == encounter.run_id,
            SpectrumRunProduct.product_id == product.id,
        ))
        if existing is not None:
            continue
        session.add(SpectrumRunProduct(
            run_id=encounter.run_id,
            product_id=product.id,
            separation_arcsec=encounter.separation_arcsec,
            score=None,
            payload_json=json.dumps({
                "link_method": "spitzer_aor_key",
                "observation_index_id": encounter.observation_index_id,
                "observation_key": observation_key,
            }, sort_keys=True),
        ))
        linked += 1
    if linked:
        session.flush()
        for run_id in {encounter.run_id for encounter in encounters}:
            run = session.get(SpectrumRun, run_id)
            if run is not None:
                run.product_count = _run_product_count(session, run_id)
    return linked


def spitzer_discovery_status(
    session_factory: sessionmaker[Session],
    target_reference: str | int,
) -> dict[str, object] | None:
    """Return the current retained Spitzer observation search for one target."""
    with session_factory() as session:
        target = resolve_target(session, target_reference)
        if target is None:
            raise KeyError(f"target not found: {target_reference}")
        run = session.scalar(select(SpectrumRun).where(
            SpectrumRun.target_id == target.id,
            SpectrumRun.provider == "spitzer_irs_obslog",
            SpectrumRun.is_current.is_(True),
        ).order_by(SpectrumRun.id.desc()).limit(1))
        if run is None:
            return None
        linked_by_key: dict[str, list[int]] = {}
        for product_id, observation_id, source_id in session.execute(
            select(
                SpectralProduct.id,
                SpectralProduct.observation_id,
                SpectralProduct.source_id,
            )
            .join(
                SpectrumRunProduct,
                SpectrumRunProduct.product_id == SpectralProduct.id,
            )
            .where(SpectrumRunProduct.run_id == run.id)
        ):
            key = str(observation_id or source_id)
            linked_by_key.setdefault(key, []).append(product_id)
        observations = []
        for encounter, observation in session.execute(
            select(SpectrumRunObservation, SpectralObservationIndex)
            .join(
                SpectralObservationIndex,
                SpectralObservationIndex.id
                == SpectrumRunObservation.observation_index_id,
            )
            .where(SpectrumRunObservation.run_id == run.id)
            .order_by(
                SpectrumRunObservation.separation_arcsec,
                SpectralObservationIndex.observation_key,
            )
        ):
            payload = json.loads(encounter.payload_json or "{}")
            payload["product_ids"] = sorted(
                linked_by_key.get(observation.observation_key, [])
            )
            observations.append(payload)
        return {
            "run_id": run.id,
            "provider": run.provider,
            "release": run.release,
            "status": run.status,
            "radius_arcsec": run.query_radius_arcsec,
            "candidate_count": len(observations),
            "product_count": run.product_count,
            "completed_at": (
                None if run.completed_at is None
                else run.completed_at.isoformat()
            ),
            "observations": observations,
        }


def _run_product_count(session: Session, run_id: int) -> int:
    return int(session.scalar(select(func.count(SpectrumRunProduct.id)).where(
        SpectrumRunProduct.run_id == run_id,
    )) or 0)


def _right_ascension_deg(value: str) -> float:
    hour, minute, second = value.split(":")
    return 15.0 * (int(hour) + int(minute) / 60.0 + float(second) / 3600.0)


def _declination_deg(value: str) -> float:
    sign = -1.0 if value.startswith("-") else 1.0
    degree, minute, second = value[1:].split(":")
    return sign * (int(degree) + int(minute) / 60.0 + float(second) / 3600.0)


def _parse_spitzer_observation(line: str) -> SpitzerObservation:
    ra = line[26:39].strip()
    dec = line[39:53].strip()
    if ra.count(":") != 2 or dec.count(":") != 2 or dec[:1] not in "+-":
        raise ValueError("Spitzer observation does not have fixed coordinates")
    if line[90:102].strip().lower() != "irsstare":
        raise ValueError("Spitzer observation is not IRS staring mode")
    label = line[146:].strip()
    return SpitzerObservation(
        aor_key=int(line[135:146].strip()),
        target_name=line[0:26].strip(),
        ra_deg=_right_ascension_deg(ra),
        dec_deg=_declination_deg(dec),
        observed_at=datetime.fromisoformat(
            f"{line[111:121].strip()}T{line[122:135].strip()}"
        ).replace(tzinfo=timezone.utc),
        observer=line[53:71].strip(),
        program_name=line[71:86].strip(),
        program_id=int(line[86:90].strip()),
        duration_minutes=float(line[102:111].strip()),
        aor_label=label or None,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
