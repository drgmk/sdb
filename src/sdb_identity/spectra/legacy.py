"""Migration of the small legacy SDB spectra tables into canonical products."""

from __future__ import annotations

import csv
import math
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from ..identifiers import normalize_identifier
from ..models.identity import ExternalIdentifier, Target
from ..models.spectra import SpectralProduct
from ..targets import resolve_targets
from .service import SpectralService, inspect_spectral_asset


@dataclass(frozen=True)
class LegacySpectrumRow:
    legacy_sdbid: str
    instrument: str
    aor_key: int
    bibcode: str | None
    private: bool


@dataclass(frozen=True)
class LegacySpectrumExclusion:
    instrument: str
    aor_key: int
    excluded: bool
    note: str | None


@dataclass(frozen=True)
class LegacySpectrumDump:
    rows: tuple[LegacySpectrumRow, ...]
    exclusions: dict[tuple[str, int], LegacySpectrumExclusion]
    simbad_main_ids: dict[str, str]


@dataclass(frozen=True)
class LegacyTargetMatch:
    legacy_sdbid: str
    status: str
    target_id: int | None = None
    sdbid: str | None = None
    method: str | None = None
    separation_arcsec: float | None = None
    candidates: tuple[str, ...] = ()


_INSERT = re.compile(r"^INSERT INTO `([^`]+)` \((.+)\)$")
_LEGACY_SDBID = re.compile(
    r"^sdb-v\d+-(\d{2})(\d{2})(\d{2}(?:\.\d+)?)([+-])"
    r"(\d{2})(\d{2})(\d{2}(?:\.\d+)?)$",
    re.IGNORECASE,
)
_AOR = re.compile(r"(?<!\d)(\d{4,})(?!\d)")


def read_legacy_spectrum_dump(path: str | Path) -> LegacySpectrumDump:
    """Read only spectra, exclusions, and SIMBAD names from a MySQL dump."""
    spectra = []
    exclusions = {}
    simbad_main_ids = {}
    for table, row in _mysql_rows(
        Path(path), {"spectra", "spectra_exclude", "simbad"},
    ):
        if table == "spectra":
            spectra.append(LegacySpectrumRow(
                legacy_sdbid=str(row["sdbid"]),
                instrument=str(row["instrument"]).lower(),
                aor_key=int(row["aor_key"]),
                bibcode=_optional_text(row.get("bibcode")),
                private=bool(row.get("private")),
            ))
        elif table == "spectra_exclude":
            value = LegacySpectrumExclusion(
                instrument=str(row["instrument"]).lower(),
                aor_key=int(row["aor_key"]),
                excluded=bool(row["exclude"]),
                note=_optional_text(row.get("note")),
            )
            exclusions[(value.instrument, value.aor_key)] = value
        elif row.get("sdbid") and row.get("main_id"):
            simbad_main_ids[str(row["sdbid"])] = str(row["main_id"])
    return LegacySpectrumDump(
        rows=tuple(spectra),
        exclusions=exclusions,
        simbad_main_ids=simbad_main_ids,
    )


def import_legacy_spectra(
    session_factory: sessionmaker[Session],
    asset_root: str | Path,
    *,
    sql_dump: str | Path,
    legacy_asset_root: str | Path,
    actor: str | None,
    reason: str | None = None,
    apply: bool = False,
    match_radius_arcsec: float = 2.0,
    ambiguity_margin_arcsec: float = 0.35,
    target_map: str | Path | None = None,
    limit: int | None = None,
) -> dict[str, object]:
    """Plan or apply a deterministic migration from the legacy spectra tables."""
    if match_radius_arcsec <= 0:
        raise ValueError("legacy target match radius must be positive")
    if ambiguity_margin_arcsec < 0:
        raise ValueError("legacy ambiguity margin cannot be negative")
    if limit is not None and limit <= 0:
        raise ValueError("legacy import limit must be positive")
    dump = read_legacy_spectrum_dump(sql_dump)
    grouped: dict[tuple[str, int], list[LegacySpectrumRow]] = defaultdict(list)
    for row in dump.rows:
        grouped[(row.instrument, row.aor_key)].append(row)
    groups = sorted(grouped.items())
    if limit is not None:
        groups = groups[:limit]
    selected_sdbids = {
        row.legacy_sdbid for _, rows in groups for row in rows
    }
    overrides = _read_target_map(target_map)
    matches, targets, roles = _resolve_legacy_targets(
        session_factory,
        selected_sdbids,
        dump.simbad_main_ids,
        overrides,
        match_radius_arcsec=match_radius_arcsec,
        ambiguity_margin_arcsec=ambiguity_margin_arcsec,
    )
    asset_index = _legacy_asset_index(
        Path(legacy_asset_root), {instrument for (instrument, _), _ in groups},
    )
    service = SpectralService(session_factory, asset_root)
    items = []
    imported = 0
    excluded = 0
    for (instrument, aor_key), rows in groups:
        item = {
            "instrument": instrument,
            "aor_key": aor_key,
            "legacy_sdbids": sorted({row.legacy_sdbid for row in rows}),
            "private": any(row.private for row in rows),
        }
        profile = _instrument_profile(instrument)
        if profile is None:
            item["status"] = "unsupported_instrument"
            items.append(item)
            continue
        unresolved = [
            asdict(matches[row.legacy_sdbid]) for row in rows
            if matches[row.legacy_sdbid].status != "matched"
        ]
        if unresolved:
            item.update(status="target_unresolved", target_matches=unresolved)
            items.append(item)
            continue
        matched_ids = sorted({
            int(matches[row.legacy_sdbid].target_id) for row in rows
        })
        contributor_ids = [
            target_id for target_id in matched_ids
            if roles.get(target_id, "unspecified") != "composite"
        ]
        composite_ids = [
            target_id for target_id in matched_ids
            if roles.get(target_id) == "composite"
        ]
        if not contributor_ids:
            item["status"] = "no_physical_contributors"
            item["targets"] = [targets[value].sdbid for value in matched_ids]
            items.append(item)
            continue
        files = asset_index.get((instrument, aor_key), ())
        if not files:
            item["status"] = "asset_missing"
            items.append(item)
            continue
        if len(files) > 1:
            item["status"] = "asset_ambiguous"
            item["files"] = [str(value) for value in files]
            items.append(item)
            continue
        source = files[0]
        try:
            inspection = inspect_spectral_asset(source, profile["format"])
        except (OSError, TypeError, ValueError) as error:
            item.update(status="asset_invalid", file=str(source), error=str(error))
            items.append(item)
            continue
        observation_id = _observation_target_id(
            targets,
            composite_ids or matched_ids,
            inspection.ra_deg,
            inspection.dec_deg,
        )
        contributor_sdbids = [targets[value].sdbid for value in contributor_ids]
        observation_sdbid = targets[observation_id].sdbid
        item.update(
            file=str(source),
            observation_target=observation_sdbid,
            contributors=contributor_sdbids,
            target_matches=[asdict(matches[row.legacy_sdbid]) for row in rows],
        )
        provider = inspection.provider or str(profile["provider"])
        release = inspection.release or "legacy"
        product_key = inspection.product_key or f"{instrument}:{aor_key}"
        with session_factory() as session:
            existing = session.scalar(select(SpectralProduct.id).where(
                SpectralProduct.provider == provider,
                SpectralProduct.release == release,
                SpectralProduct.product_key == product_key,
            ))
        if existing is not None:
            item.update(status="already_imported", product_id=existing)
            items.append(item)
            continue
        if not apply:
            item["status"] = "ready"
            items.append(item)
            continue
        metadata = dict(inspection.metadata or {})
        metadata["legacy_sdb"] = {
            "instrument": instrument,
            "aor_key": aor_key,
            "sdbids": item["legacy_sdbids"],
            "private": item["private"],
            "sql_dump": Path(sql_dump).name,
        }
        imported_product = service.import_file(
            source,
            provider=provider,
            release=release,
            product_key=product_key,
            source_id=inspection.source_id or str(aor_key),
            format=str(profile["format"]),
            observation_target=observation_sdbid,
            contributors=contributor_sdbids,
            actor=actor,
            reason=reason or f"Migrated legacy {instrument} spectrum {aor_key}",
            instrument=inspection.instrument or str(profile["instrument"]),
            mode=inspection.mode,
            observation_id=inspection.observation_id or str(aor_key),
            target_name=inspection.target_name,
            ra_deg=inspection.ra_deg,
            dec_deg=inspection.dec_deg,
            observed_at=inspection.observed_at,
            bibcode=inspection.bibcode or _first_bibcode(rows),
            metadata=metadata,
            segments=inspection.segments,
        )
        exclusion = dump.exclusions.get((instrument, aor_key))
        if exclusion is not None and exclusion.excluded:
            service.set_product_included(
                imported_product.product_id,
                False,
                actor=actor,
                reason=(
                    f"Legacy exclusion: {exclusion.note}"
                    if exclusion.note else "Preserved legacy spectrum exclusion"
                ),
            )
            excluded += 1
        imported += 1
        item.update(
            status="imported",
            product_id=imported_product.product_id,
            excluded=bool(exclusion and exclusion.excluded),
            exclusion_note=None if exclusion is None else exclusion.note,
        )
        items.append(item)
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        counts[str(item["status"])] += 1
    return {
        "mode": "applied" if apply else "preview",
        "legacy_row_count": len(dump.rows),
        "legacy_group_count": len(grouped),
        "selected_group_count": len(groups),
        "legacy_exclusion_count": sum(
            value.excluded for value in dump.exclusions.values()
        ),
        "status_counts": dict(sorted(counts.items())),
        "imported_count": imported,
        "excluded_count": excluded,
        "items": items,
    }


def _resolve_legacy_targets(
    session_factory: sessionmaker[Session],
    legacy_sdbids: set[str],
    simbad_main_ids: dict[str, str],
    overrides: dict[str, str],
    *,
    match_radius_arcsec: float,
    ambiguity_margin_arcsec: float,
) -> tuple[dict[str, LegacyTargetMatch], dict[int, Target], dict[int, str]]:
    with session_factory() as session:
        targets = {target.id: target for target in session.scalars(select(Target))}
        identifiers: dict[str, set[int]] = defaultdict(set)
        for value, target_id in session.execute(select(
            ExternalIdentifier.normalized_value, ExternalIdentifier.target_id,
        )):
            identifiers[str(value)].add(int(target_id))
        roles = {
            int(target_id): str(role) for target_id, role in session.execute(
                text("SELECT target_id, role FROM current_target_lifecycle")
            )
        }
        results = {}
        for legacy_sdbid in sorted(legacy_sdbids):
            if legacy_sdbid in overrides:
                override_targets = resolve_targets(
                    session, overrides[legacy_sdbid],
                )
                if not override_targets:
                    results[legacy_sdbid] = LegacyTargetMatch(
                        legacy_sdbid, "override_missing",
                    )
                elif len(override_targets) > 1:
                    results[legacy_sdbid] = LegacyTargetMatch(
                        legacy_sdbid,
                        "override_ambiguous",
                        candidates=tuple(
                            value.sdbid for value in override_targets
                        ),
                    )
                else:
                    target = override_targets[0]
                    results[legacy_sdbid] = LegacyTargetMatch(
                        legacy_sdbid, "matched", target.id, target.sdbid,
                        "target_map",
                    )
                continue
            direct_targets = resolve_targets(session, legacy_sdbid)
            if len(direct_targets) == 1:
                direct = direct_targets[0]
                results[legacy_sdbid] = LegacyTargetMatch(
                    legacy_sdbid, "matched", direct.id, direct.sdbid,
                    "identifier",
                )
                continue
            main_id = simbad_main_ids.get(legacy_sdbid)
            candidate_ids = (
                identifiers.get(normalize_identifier(main_id), set())
                if main_id else set()
            )
            coordinate = _legacy_sdbid_position(legacy_sdbid)
            candidates = (
                list(targets.values())
                if not candidate_ids else [targets[value] for value in candidate_ids]
            )
            matched = _coordinate_target_match(
                legacy_sdbid,
                coordinate,
                candidates,
                match_radius_arcsec=match_radius_arcsec,
                ambiguity_margin_arcsec=ambiguity_margin_arcsec,
                method="simbad_id_position" if candidate_ids else "sdbid_position",
            )
            results[legacy_sdbid] = matched
    return results, targets, roles


def _coordinate_target_match(
    legacy_sdbid: str,
    position: tuple[float, float] | None,
    targets: list[Target],
    *,
    match_radius_arcsec: float,
    ambiguity_margin_arcsec: float,
    method: str,
) -> LegacyTargetMatch:
    if position is None or not targets:
        return LegacyTargetMatch(legacy_sdbid, "not_found")
    separations = _separations_arcsec(position, targets)
    order = np.argsort(separations)
    first = int(order[0])
    if float(separations[first]) > match_radius_arcsec:
        return LegacyTargetMatch(legacy_sdbid, "not_found")
    close = [
        int(value) for value in order
        if float(separations[int(value)]) <= match_radius_arcsec
    ]
    if (
        len(close) > 1
        and float(separations[close[1]] - separations[close[0]])
        <= ambiguity_margin_arcsec
    ):
        return LegacyTargetMatch(
            legacy_sdbid,
            "ambiguous",
            separation_arcsec=float(separations[first]),
            candidates=tuple(targets[value].sdbid for value in close),
        )
    target = targets[first]
    return LegacyTargetMatch(
        legacy_sdbid,
        "matched",
        target.id,
        target.sdbid,
        method,
        float(separations[first]),
    )


def _legacy_asset_index(
    root: Path, instruments: set[str],
) -> dict[tuple[str, int], tuple[Path, ...]]:
    root = root.expanduser().resolve()
    result: dict[tuple[str, int], list[Path]] = defaultdict(list)
    for instrument in instruments:
        profile = _instrument_profile(instrument)
        if profile is None:
            continue
        directory = next(
            (
                root / relative for relative in profile["directories"]
                if (root / relative).is_dir()
            ),
            None,
        )
        if directory is None:
            continue
        for suffix in profile["suffixes"]:
            for path in directory.rglob(f"*{suffix}"):
                for value in _AOR.findall(path.name):
                    result[(instrument, int(value))].append(path.resolve())
    return {
        key: tuple(sorted(set(values))) for key, values in result.items()
    }


def _instrument_profile(instrument: str) -> dict[str, object] | None:
    return {
        "irsstare": {
            "provider": "cassis_irs",
            "format": "cassis-irs",
            "instrument": "Spitzer IRS",
            "directories": (Path("cassis/irsstare"), Path("irsstare"), Path(".")),
            "suffixes": (".fits", ".fits.gz"),
        },
        "visir": {
            "provider": "legacy_visir", "format": "csv", "instrument": "VISIR",
            "directories": (Path("visir"),), "suffixes": (".csv",),
        },
        "spex": {
            "provider": "legacy_spex", "format": "spex", "instrument": "IRTF SpeX",
            "directories": (Path("irtf_spex"), Path("spex")), "suffixes": (".fits",),
        },
        "csv": {
            "provider": "legacy_csv", "format": "csv", "instrument": "local",
            "directories": (Path("csv"),), "suffixes": (".csv",),
        },
    }.get(instrument)


def _observation_target_id(
    targets: dict[int, Target],
    candidate_ids: list[int],
    ra_deg: float | None,
    dec_deg: float | None,
) -> int:
    candidates = [targets[value] for value in candidate_ids]
    if ra_deg is None or dec_deg is None:
        return min(candidates, key=lambda target: target.sdbid).id
    separations = _separations_arcsec((ra_deg, dec_deg), candidates)
    return candidates[int(np.argmin(separations))].id


def _separations_arcsec(
    position: tuple[float, float], targets: list[Target],
) -> np.ndarray:
    ra = math.radians(position[0])
    dec = math.radians(position[1])
    target_ra = np.radians([value.ra2000_deg for value in targets])
    target_dec = np.radians([value.dec2000_deg for value in targets])
    cosine = (
        math.sin(dec) * np.sin(target_dec)
        + math.cos(dec) * np.cos(target_dec) * np.cos(target_ra - ra)
    )
    return np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0))) * 3600.0


def _legacy_sdbid_position(value: str) -> tuple[float, float] | None:
    match = _LEGACY_SDBID.fullmatch(value)
    if match is None:
        return None
    hour, minute, second, sign, degree, arcminute, arcsecond = match.groups()
    ra_deg = 15.0 * (
        int(hour) + int(minute) / 60.0 + float(second) / 3600.0
    )
    dec_deg = int(degree) + int(arcminute) / 60.0 + float(arcsecond) / 3600.0
    if sign == "-":
        dec_deg *= -1
    return ra_deg, dec_deg


def _read_target_map(path: str | Path | None) -> dict[str, str]:
    if path is None:
        return {}
    with Path(path).expanduser().open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        required = {"legacy_sdbid", "target"}
        if not required <= set(reader.fieldnames or ()):
            raise ValueError("target map needs legacy_sdbid,target columns")
        return {
            str(row["legacy_sdbid"]).strip(): str(row["target"]).strip()
            for row in reader
            if str(row.get("legacy_sdbid") or "").strip()
        }


def _mysql_rows(
    path: Path, wanted: set[str],
) -> Iterator[tuple[str, dict[str, object]]]:
    with path.expanduser().open(encoding="latin-1") as handle:
        for line in handle:
            match = _INSERT.match(line.rstrip("\r\n"))
            if match is None or match.group(1) not in wanted:
                continue
            table = match.group(1)
            columns = re.findall(r"`([^`]+)`", match.group(2))
            body = []
            for value_line in handle:
                if value_line.strip() == "VALUES":
                    continue
                body.append(value_line)
                if value_line.rstrip().endswith(";"):
                    break
            for values in _parse_mysql_tuples("".join(body)):
                if len(values) != len(columns):
                    raise ValueError(
                        f"{table} dump row has {len(values)} values for "
                        f"{len(columns)} columns"
                    )
                yield table, dict(zip(columns, values))


def _parse_mysql_tuples(value: str) -> Iterator[list[object]]:
    index = 0
    while index < len(value):
        while index < len(value) and value[index] in " \t\r\n,;":
            index += 1
        if index >= len(value):
            return
        if value[index] != "(":
            raise ValueError(f"expected '(' in MySQL VALUES near {value[index:index+30]!r}")
        index += 1
        row = []
        while True:
            while index < len(value) and value[index].isspace():
                index += 1
            parsed, index = _parse_mysql_value(value, index)
            row.append(parsed)
            while index < len(value) and value[index].isspace():
                index += 1
            if index >= len(value):
                raise ValueError("unterminated MySQL VALUES tuple")
            if value[index] == ",":
                index += 1
                continue
            if value[index] == ")":
                index += 1
                break
            raise ValueError(f"expected ',' or ')' in MySQL VALUES at {index}")
        yield row


def _parse_mysql_value(value: str, index: int) -> tuple[object, int]:
    if index >= len(value):
        raise ValueError("missing MySQL value")
    if value[index] == "'":
        index += 1
        result = []
        escapes = {"0": "\0", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a"}
        while index < len(value):
            character = value[index]
            if character == "\\":
                index += 1
                if index >= len(value):
                    raise ValueError("unterminated MySQL escape")
                result.append(escapes.get(value[index], value[index]))
                index += 1
            elif character == "'":
                if index + 1 < len(value) and value[index + 1] == "'":
                    result.append("'")
                    index += 2
                else:
                    return "".join(result), index + 1
            else:
                result.append(character)
                index += 1
        raise ValueError("unterminated MySQL string")
    end = index
    while end < len(value) and value[end] not in ",)":
        end += 1
    token = value[index:end].strip()
    if token.upper() == "NULL":
        return None, end
    try:
        return int(token), end
    except ValueError:
        try:
            return float(token), end
        except ValueError:
            return token, end


def _optional_text(value: object) -> str | None:
    clean = str(value or "").strip()
    return clean or None


def _first_bibcode(rows: Iterable[LegacySpectrumRow]) -> str | None:
    return next((row.bibcode for row in rows if row.bibcode), None)
