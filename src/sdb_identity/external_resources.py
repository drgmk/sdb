"""Portable links from catalog measurements to stand-alone data products."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Iterable, Mapping

import yaml


RESOURCE_MANIFEST_VERSION = 1


def measurement_external_resources(
    provider: str,
    band: str,
    payload: Mapping[str, object] | None,
    provenance: Iterable[object],
) -> tuple[dict[str, object], ...]:
    """Project provider payloads into a small provider-neutral link shape."""
    if provider != "tldr_pacs" or payload is None:
        return ()
    url = next((
        getattr(item, "access_url", None)
        for item in provenance
        if getattr(item, "access_url", None)
    ), None)
    if not url:
        return ()
    try:
        rows = json.loads(str(payload.get("photometry_json") or "[]"))
    except (TypeError, json.JSONDecodeError):
        return ()
    observation_ids = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            row_band = f"PACS{int(round(float(row.get('wav'))))}"
        except (TypeError, ValueError):
            continue
        if row_band != band:
            continue
        observation_ids.extend(
            str(value).strip() for value in (row.get("obsids") or [])
            if str(value).strip()
        )
    return ({
        "provider": "tldr_pacs",
        "label": "Herschel/PACS images",
        "url": str(url),
        "observation_ids": sorted(dict.fromkeys(observation_ids)),
    },)


def write_resource_manifest(
    path: str | Path,
    resources: Iterable[Mapping[str, object]],
) -> Path | None:
    """Atomically write resources.yml, or remove it when no links remain."""
    path = Path(path)
    rows = [dict(value) for value in resources]
    if not rows:
        path.unlink(missing_ok=True)
        return None
    content = yaml.safe_dump(
        {"version": RESOURCE_MANIFEST_VERSION, "resources": rows},
        sort_keys=False,
        allow_unicode=True,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_value = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    os.close(descriptor)
    temporary = Path(temporary_value)
    try:
        temporary.write_text(content, encoding="utf-8")
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            temporary.unlink()
            return path
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path
