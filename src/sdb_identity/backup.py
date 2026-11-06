"""Consistent, verified backups of the SDB SQLite databases and local state."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping


_SNAPSHOT_RE = re.compile(r"^\d{8}T\d{6}Z(?:-\d+)?$")
_INCLUDE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def parse_include(value: str) -> tuple[str, Path]:
    """Parse a ``NAME=PATH`` extra-backup specification."""

    name, separator, raw_path = value.partition("=")
    if not separator or not _INCLUDE_NAME_RE.fullmatch(name):
        raise ValueError(
            "--include must be NAME=PATH, where NAME contains only letters, "
            "numbers, '.', '_' or '-'"
        )
    if not raw_path:
        raise ValueError("--include path must not be empty")
    return name, Path(raw_path).expanduser().resolve()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path, root: Path) -> dict[str, object]:
    return {
        "path": str(path.relative_to(root)),
        "size": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _backup_sqlite(source: Path, destination: Path) -> dict[str, object]:
    if not source.is_file():
        raise FileNotFoundError(f"database does not exist: {source}")

    source_connection = sqlite3.connect(source)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(destination_connection)
        integrity = destination_connection.execute(
            "PRAGMA integrity_check"
        ).fetchall()
    finally:
        destination_connection.close()
        source_connection.close()

    result = [str(row[0]) for row in integrity]
    if result != ["ok"]:
        raise RuntimeError(
            f"backup integrity check failed for {source}: {'; '.join(result)}"
        )
    os.chmod(destination, 0o600)
    return {
        "source": str(source),
        "file": destination.name,
        "size": destination.stat().st_size,
        "sha256": _sha256(destination),
        "integrity_check": "ok",
    }


def _copy_extra(source: Path, destination: Path) -> list[dict[str, object]]:
    if not source.exists():
        raise FileNotFoundError(f"included backup path does not exist: {source}")
    if source.is_symlink():
        source = source.resolve(strict=True)

    if source.is_dir():
        shutil.copytree(source, destination)
    elif source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    else:
        raise ValueError(f"included backup path is not a file or directory: {source}")

    files = [destination] if destination.is_file() else sorted(
        path for path in destination.rglob("*") if path.is_file()
    )
    return [_file_record(path, destination.parent) for path in files]


def _snapshot_name(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _available_destination(root: Path, name: str) -> Path:
    candidate = root / name
    suffix = 1
    while candidate.exists():
        candidate = root / f"{name}-{suffix}"
        suffix += 1
    return candidate


def _prune_snapshots(root: Path, keep: int) -> list[str]:
    if keep < 1:
        return []
    snapshots = sorted(
        (
            path for path in root.iterdir()
            if path.is_dir() and _SNAPSHOT_RE.fullmatch(path.name)
        ),
        key=lambda path: path.name,
        reverse=True,
    )
    removed: list[str] = []
    for path in snapshots[keep:]:
        shutil.rmtree(path)
        removed.append(path.name)
    return removed


def create_backup(
    *,
    output_dir: str | Path,
    databases: Mapping[str, str | Path],
    includes: Iterable[tuple[str, str | Path]] = (),
    keep: int = 14,
    now: datetime | None = None,
) -> dict[str, object]:
    """Create one atomic backup snapshot and prune old successful snapshots."""

    if keep < 0:
        raise ValueError("keep must be zero or greater")
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)

    created_at = now or datetime.now(timezone.utc)
    destination = _available_destination(root, _snapshot_name(created_at))
    staging = Path(tempfile.mkdtemp(prefix=".sdb-backup-", dir=root))
    os.chmod(staging, 0o700)
    try:
        database_records: dict[str, object] = {}
        for role, source_value in databases.items():
            source = Path(source_value).expanduser().resolve()
            filename = {
                "main": "sdb.sqlite",
                "reference": "sdb-reference.sqlite",
                "cache": "sdb-cache.sqlite",
            }.get(role, f"{role}.sqlite")
            database_records[role] = _backup_sqlite(source, staging / filename)

        include_records: dict[str, object] = {}
        extras_root = staging / "extras"
        for name, source_value in includes:
            if not _INCLUDE_NAME_RE.fullmatch(name):
                raise ValueError(f"invalid included backup name: {name}")
            if name in include_records:
                raise ValueError(f"duplicate included backup name: {name}")
            source = Path(source_value).expanduser().resolve()
            records = _copy_extra(source, extras_root / name)
            include_records[name] = {
                "source": str(source),
                "files": records,
                "size": sum(int(record["size"]) for record in records),
            }

        manifest = {
            "format": "sdb-backup-v1",
            "created_at": created_at.astimezone(timezone.utc).isoformat(),
            "databases": database_records,
            "includes": include_records,
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        staging.rename(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    removed = _prune_snapshots(root, keep)
    return {
        "path": str(destination),
        "created_at": manifest["created_at"],
        "databases": sorted(database_records),
        "includes": sorted(include_records),
        "retained": keep,
        "removed": removed,
    }

