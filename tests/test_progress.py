from __future__ import annotations

import json

from sdb_identity.progress import ProgressReporter


def test_progress_auto_detection_and_overrides(monkeypatch):
    monkeypatch.setattr("sys.stderr.isatty", lambda: False)

    assert not ProgressReporter.for_cli().enabled
    assert ProgressReporter.for_cli(force=True).enabled
    assert not ProgressReporter.for_cli(quiet=True, force=True).enabled

    monkeypatch.setattr("sys.stderr.isatty", lambda: True)

    assert ProgressReporter.for_cli().enabled


def test_progress_events_are_written_when_interactive_output_is_quiet(
    tmp_path, monkeypatch,
):
    path = tmp_path / "progress.jsonl"
    monkeypatch.setenv("SDB_PROGRESS_FILE", str(path))
    monkeypatch.setattr("sys.stderr.isatty", lambda: False)
    reporter = ProgressReporter.for_cli(quiet=True)

    assert list(reporter.iter(
        ("one", "two"), desc="Resolving identifiers", total=2, unit="target"
    )) == ["one", "two"]
    reporter.step("Updating providers")

    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert reporter.enabled is False
    assert [(event["description"], event["current"], event["total"]) for event in events] == [
        ("Resolving identifiers", 0, 2),
        ("Resolving identifiers", 1, 2),
        ("Resolving identifiers", 2, 2),
        ("Updating providers", None, None),
    ]
