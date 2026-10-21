"""Portable target names carried alongside an exported fit package."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Mapping

import yaml


IDENTITY_MANIFEST_VERSION = 1


class _IndentedSafeDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def write_identity_manifest(
    path: str | Path,
    aliases_by_sdbid: Mapping[str, tuple[str, ...]],
) -> Path:
    """Atomically write search aliases without changing fitting inputs."""

    targets = {}
    for sdbid, aliases in sorted(aliases_by_sdbid.items()):
        clean_sdbid = str(sdbid).strip()
        if not clean_sdbid:
            raise ValueError("identity manifest target IDs must be non-empty")
        values = tuple(sorted(dict.fromkeys(
            str(value).strip() for value in aliases if str(value).strip()
        ), key=str.casefold))
        targets[clean_sdbid] = {"aliases": list(values)}

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_value = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    os.close(descriptor)
    temporary = Path(temporary_value)
    try:
        content = yaml.dump(
            {
                "version": IDENTITY_MANIFEST_VERSION,
                "targets": targets,
            },
            Dumper=_IndentedSafeDumper,
            sort_keys=False,
            default_flow_style=False,
            allow_unicode=True,
        )
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            temporary.unlink()
            return path
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path
