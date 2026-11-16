from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from sdb_identity.backup import create_backup, parse_include
from sdb_identity.cli import main


def _database(path, value: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE example (value TEXT NOT NULL)")
        connection.execute("INSERT INTO example VALUES (?)", (value,))
        connection.commit()
    finally:
        connection.close()


def test_create_backup_verifies_databases_and_included_files(tmp_path):
    database = tmp_path / "live.sqlite"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "spectrum.fits").write_bytes(b"spectrum")
    _database(database, "preserved")

    result = create_backup(
        output_dir=tmp_path / "backups",
        databases={"main": database},
        includes=[("assets", assets)],
        now=datetime(2026, 11, 7, 1, 2, 3, tzinfo=timezone.utc),
    )

    snapshot = tmp_path / "backups" / "20261107T010203Z"
    assert result["path"] == str(snapshot)
    assert (snapshot / "extras" / "assets" / "spectrum.fits").read_bytes() == b"spectrum"
    with sqlite3.connect(snapshot / "sdb.sqlite") as connection:
        assert connection.execute("SELECT value FROM example").fetchone() == (
            "preserved",
        )
    manifest = json.loads((snapshot / "manifest.json").read_text())
    assert manifest["databases"]["main"]["integrity_check"] == "ok"
    assert len(manifest["databases"]["main"]["sha256"]) == 64
    assert manifest["includes"]["assets"]["size"] == len(b"spectrum")


def test_backup_retention_only_prunes_snapshot_directories(tmp_path):
    database = tmp_path / "live.sqlite"
    backup_root = tmp_path / "backups"
    _database(database, "value")
    (backup_root / "notes").mkdir(parents=True)

    for day in range(1, 4):
        create_backup(
            output_dir=backup_root,
            databases={"main": database},
            keep=2,
            now=datetime(2026, 11, day, tzinfo=timezone.utc),
        )

    assert sorted(path.name for path in backup_root.iterdir()) == [
        "20261102T000000Z",
        "20261103T000000Z",
        "notes",
    ]


def test_backup_cli_can_include_reference_and_extra_state(tmp_path, capsys):
    database = tmp_path / "main.sqlite"
    reference = tmp_path / "reference.sqlite"
    operator = tmp_path / "sdf-operator.sqlite"
    config = tmp_path / "sdb.toml"
    _database(database, "main")
    _database(reference, "reference")
    _database(operator, "operator")
    config.write_text("[operator]\nactor = 'test'\n")

    assert main([
        "--database", str(database),
        "--reference-database", str(reference),
        "backup", str(tmp_path / "backups"),
        "--include-reference",
        "--include-database", f"sdf-operator={operator}",
        "--include", f"config={config}",
        "--keep", "3",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    snapshot = result["path"]
    assert result["databases"] == ["main", "reference", "sdf-operator"]
    assert result["includes"] == ["config"]
    assert (tmp_path / "backups").is_dir()
    snapshot = tmp_path / "backups" / snapshot.split("/")[-1]
    assert (snapshot / "sdb-reference.sqlite").is_file()
    with sqlite3.connect(snapshot / "sdf-operator.sqlite") as connection:
        assert connection.execute("SELECT value FROM example").fetchone() == (
            "operator",
        )


def test_backup_cli_rejects_duplicate_database_names(tmp_path, capsys):
    database = tmp_path / "main.sqlite"
    _database(database, "main")

    assert main([
        "--database", str(database),
        "backup", str(tmp_path / "backups"),
        "--include-database", f"main={database}",
    ]) == 2

    assert "duplicate included database name: main" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["path", "bad/name=/tmp/x", "=path"])
def test_parse_include_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        parse_include(value)

