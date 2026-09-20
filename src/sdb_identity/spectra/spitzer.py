"""Local Spitzer IRS observation-log index and motion-aware lookup."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from astropy.time import Time
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ..astrometry import angular_separation_arcsec, propagate_to_epoch
from ..models.identity import AstrometricSolution
from ..models.spectra import SpectralObservationIndex
from ..providers import Astrometry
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
        solution = session.get(AstrometricSolution, target.canonical_astrometry_id)
        if solution is None:
            native = Astrometry(
                target.ra2000_deg, target.dec2000_deg, 2000.0,
                source="target",
            )
        else:
            native = Astrometry(
                solution.ra_deg,
                solution.dec_deg,
                solution.epoch,
                solution.pm_ra_cosdec_masyr,
                solution.pm_dec_masyr,
                source=solution.source,
                source_id=solution.source_id,
            )
        date_min, date_max = session.execute(select(
            func.min(SpectralObservationIndex.observed_at),
            func.max(SpectralObservationIndex.observed_at),
        ).where(
            SpectralObservationIndex.provider == "spitzer_irs_obslog",
            SpectralObservationIndex.active.is_(True),
        )).one()
        if date_min is None or date_max is None:
            return ()
        epochs = (
            float(Time(date_min, scale="utc").jyear),
            float(Time(date_max, scale="utc").jyear),
        )
        track_margin = max(
            angular_separation_arcsec(
                Astrometry(native.ra_deg, native.dec_deg, epoch),
                propagate_to_epoch(native, epoch),
                epoch=epoch,
            )
            for epoch in epochs
        )
        margin_deg = (track_margin + radius_arcsec) / 3600.0
        cos_dec = max(abs(math.cos(math.radians(native.dec_deg))), 0.01)
        ra_delta = func.abs(SpectralObservationIndex.ra_deg - native.ra_deg)
        wrapped_ra_delta = func.min(ra_delta, 360.0 - ra_delta)
        candidates = list(session.scalars(
            select(SpectralObservationIndex).where(
                SpectralObservationIndex.provider == "spitzer_irs_obslog",
                SpectralObservationIndex.active.is_(True),
                SpectralObservationIndex.dec_deg.between(
                    native.dec_deg - margin_deg,
                    native.dec_deg + margin_deg,
                ),
                wrapped_ra_delta <= margin_deg / cos_dec,
            )
        ))

    matches = []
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
