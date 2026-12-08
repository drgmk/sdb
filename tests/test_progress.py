from __future__ import annotations

import json
from threading import Event
from types import SimpleNamespace

from sdb_identity.catalogs.adapters.vizier import query_by_target
from sdb_identity.progress import ProgressReporter, remote_request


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


def test_terminal_message_does_not_create_progress_event(tmp_path, capsys):
    path = tmp_path / "progress.jsonl"
    reporter = ProgressReporter(enabled=True, event_path=str(path))

    reporter.terminal_message("Export complete")

    assert capsys.readouterr() == ("", "Export complete\n")
    assert not path.exists()


def test_slow_activity_reports_actual_endpoint_from_provider_worker(tmp_path):
    seen = Event()
    path = tmp_path / "progress.jsonl"

    class TestReporter(ProgressReporter):
        def _event(self, description, **counts):
            super()._event(description, **counts)
            if "waiting on VizieR mirror.example" in description:
                seen.set()

    reporter = TestReporter(event_path=str(path), heartbeat_seconds=0.01)

    def query(_context):
        with remote_request("VizieR mirror.example"):
            assert seen.wait(3)
        return []

    with reporter.activity(
        "gaia_dr3: batch 2/4 (5 targets)", announce=False,
        current=1, total=4, unit="chunk",
    ):
        assert query_by_target(
            [SimpleNamespace(target_id=1, sdbid="target")],
            query, workers=1, label="Gaia",
        ) == {1: []}

    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert any(
        "still working" in item["description"]
        and "VizieR mirror.example" in item["description"]
        and (item["current"], item["total"], item["unit"]) == (1, 4, "chunk")
        for item in events
    )


def test_activity_is_silent_if_progress_is_disabled(capsys):
    with ProgressReporter().activity("Local snapshot"):
        with remote_request("test endpoint"):
            pass
    assert capsys.readouterr() == ("", "")
