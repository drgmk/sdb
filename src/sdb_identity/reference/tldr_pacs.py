"""Local TLDR PACS publication manifest as an SDB reference snapshot."""

from __future__ import annotations

import json
import math
from pathlib import Path

from astropy.table import Table


class TldrPacsSnapshotClient:
    """Read the portable static-publication manifest without product paths."""

    provider = "local"
    local = True

    def __init__(
        self,
        manifest_path: str | Path,
        *,
        base_url: str | None = None,
    ):
        self.manifest_path = Path(manifest_path).expanduser().resolve()
        self.base_url_override = base_url
        self._manifest: dict[str, object] | None = None

    def _load(self) -> dict[str, object]:
        if self._manifest is not None:
            return self._manifest
        try:
            value = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(
                f"cannot read TLDR PACS manifest {self.manifest_path}: {error}"
            ) from error
        if not isinstance(value, dict):
            raise ValueError("TLDR PACS manifest must contain a JSON object")
        if value.get("schema_version") != 1:
            raise ValueError(
                "TLDR PACS manifest schema_version must be 1"
            )
        if value.get("scope") != "all":
            raise ValueError(
                "TLDR PACS reference import requires a full publication (scope=all)"
            )
        if not isinstance(value.get("sources"), dict):
            raise ValueError("TLDR PACS manifest sources must be an object")
        if not value.get("catalogue_digest"):
            raise ValueError("TLDR PACS manifest has no catalogue_digest")
        base_url = self.base_url_override or value.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError(
                "TLDR PACS publication needs catalogs.tldr_pacs.base_url "
                "or a non-empty manifest base_url"
            )
        value = dict(value)
        value["_effective_base_url"] = base_url.strip()
        self._manifest = value
        return value

    @staticmethod
    def _join_url(base_url: str, relative: str) -> str:
        return base_url.rstrip("/") + "/" + relative.lstrip("/")

    def fetch_tables(self, catalog: str):
        if catalog != "TLDR/PACS":
            raise KeyError(f"unsupported local catalogue: {catalog}")
        manifest = self._load()
        rows = []
        base_url = str(manifest["_effective_base_url"])
        for source_key, source in sorted(manifest["sources"].items()):
            if not isinstance(source, dict):
                raise ValueError(f"TLDR PACS source {source_key!r} is not an object")
            if source.get("key") != source_key:
                raise ValueError(f"TLDR PACS source key mismatch: {source_key}")
            photometry = source.get("photometry")
            aliases = source.get("aliases")
            if not isinstance(photometry, list) or not isinstance(aliases, list):
                raise ValueError(
                    f"TLDR PACS source {source_key} has invalid photometry or aliases"
                )
            positions = [
                (row.get("ra"), row.get("de"))
                for row in photometry if isinstance(row, dict)
                and _finite(row.get("ra")) and _finite(row.get("de"))
            ]
            if not positions:
                raise ValueError(f"TLDR PACS source {source_key} has no position")
            ra, dec = _mean_position(positions)
            relative_url = source.get("url")
            if not isinstance(relative_url, str) or not relative_url:
                raise ValueError(f"TLDR PACS source {source_key} has no URL")
            rows.append({
                "source_key": source_key,
                "simbad_name": str(source.get("simbad_name") or ""),
                "simbad_main_id": str(source.get("simbad_main_id") or ""),
                "aliases_json": json.dumps(
                    aliases, ensure_ascii=True, separators=(",", ":")
                ),
                "source_url": self._join_url(base_url, relative_url),
                "ra": ra,
                "de": dec,
                "photometry_json": json.dumps(
                    photometry, ensure_ascii=True, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ),
                "obsids_json": json.dumps(
                    source.get("all_obsids") or source.get("obsids") or [],
                    ensure_ascii=True, separators=(",", ":"),
                ),
                "catalogue_digest": str(manifest["catalogue_digest"]),
                "content_digest": str(manifest.get("content_digest") or ""),
            })
        table = Table(rows=rows)
        table.meta = {
            "name": "TLDR/PACS/sources",
            "description": "Published TLDR PACS sources with adopted photometry",
            "manifest_schema_version": 1,
            "catalogue_digest": manifest["catalogue_digest"],
        }
        return [table]

    def fetch_readme(self, catalog: str) -> str:
        manifest = self._load()
        contract = manifest.get("photometry_contract") or {}
        flags = manifest.get("flag_definitions") or {}
        return (
            "TLDR PACS static publication manifest v1\n\n"
            f"Catalogue digest: {manifest['catalogue_digest']}\n"
            f"Photometry contract: {json.dumps(contract, sort_keys=True)}\n"
            f"Flag definitions: {json.dumps(flags, sort_keys=True)}\n"
        )

    def source_url(self, catalog: str) -> str:
        manifest = self._load()
        return self._join_url(
            str(manifest["_effective_base_url"]), "manifest.json"
        )


def _finite(value: object) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _mean_position(positions: list[tuple[object, object]]) -> tuple[float, float]:
    """Average close band positions without failing across RA zero."""
    radians = [math.radians(float(value[0])) for value in positions]
    ra = math.degrees(math.atan2(
        sum(math.sin(value) for value in radians),
        sum(math.cos(value) for value in radians),
    )) % 360.0
    dec = sum(float(value[1]) for value in positions) / len(positions)
    return ra, dec
