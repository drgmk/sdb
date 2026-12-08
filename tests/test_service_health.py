from __future__ import annotations

import json

import pytest
import requests

from sdb_identity import service_health
from sdb_identity.cli import main
from sdb_identity.config import SdbConfig


@pytest.fixture(autouse=True)
def clear_mirror_env(monkeypatch):
    for key in (
        "SDB_SIMBAD_SERVER", "SDB_VIZIER_SERVER", "SDB_VIZIER_SERVERS",
        "SDB_2MASS_BACKEND",
    ):
        monkeypatch.delenv(key, raising=False)


def test_probe_inventory_keeps_spares_separate_from_runtime():
    config = SdbConfig({"mirrors": {
        "simbad": "primary.example",
        "vizier": ["first.example", "second.example"],
        "check": {
            "simbad": ["https://primary.example/simbad/", "spare.example"],
            "vizier": ["second.example", "third.example"],
        },
    }})

    probes = service_health.service_probes(config, ["simbad", "vizier"])

    assert [(p.service, p.role, p.endpoint) for p in probes] == [
        ("simbad", "primary", "https://primary.example/simbad/sim-tap/sync"),
        ("simbad", "check only", "https://spare.example/simbad/sim-tap/sync"),
        ("vizier", "primary", "https://first.example/viz-bin/votable"),
        ("vizier", "fallback", "https://second.example/viz-bin/votable"),
        ("vizier", "check only", "https://third.example/viz-bin/votable"),
    ]


def test_probe_inventory_reports_server_override_and_configured_spare(monkeypatch):
    monkeypatch.setenv("SDB_VIZIER_SERVERS", "override.example,backup.example")
    config = SdbConfig({"mirrors": {"vizier": "configured.example"}})

    probes = service_health.service_probes(config, ["vizier"])

    assert [(p.endpoint, p.role) for p in probes] == [
        ("https://override.example/viz-bin/votable", "primary"),
        ("https://backup.example/viz-bin/votable", "fallback"),
        ("https://configured.example/viz-bin/votable", "check only"),
    ]


def test_vizier_probe_uses_selected_host_without_cache(monkeypatch):
    import astroquery.vizier

    class Vizier:
        def __init__(self, *, vizier_server, columns, row_limit):
            assert vizier_server == "spare.example"
            assert row_limit == 10
            assert "Source" in columns

        def query_region(self, coordinate, *, radius, catalog, cache):
            assert self.TIMEOUT == 3
            assert catalog == "I/355/gaiadr3"
            assert radius.to_value("arcsec") == 10
            assert cache is False
            return [[{
                "Source": "4689416169049079424",
                "RA_ICRS": coordinate.ra.deg,
                "DE_ICRS": coordinate.dec.deg,
            }]]

    monkeypatch.setattr(astroquery.vizier, "Vizier", Vizier)
    config = SdbConfig({"mirrors": {
        "vizier": "primary.example",
        "check": {"vizier": ["spare.example"]},
    }})
    _, spare = service_health.service_probes(config, ["vizier"])
    assert service_health._probe(spare, 3) == "Gaia DR3 4689416169049079424"


@pytest.mark.parametrize(("error", "status"), [
    (requests.Timeout("read timed out"), "timeout"),
    (requests.ConnectionError("DNS lookup failed"), "network_error"),
    (requests.HTTPError("429 Client Error"), "rate_limited"),
    (requests.HTTPError("503 Server Error"), "http_error"),
    (service_health.MissingProbeData("fixture missing"), "missing_expected_data"),
    (service_health.UnexpectedProbeResponse("<html>maintenance</html>"), "unexpected_response"),
])
def test_one_probe_error_does_not_hide_other_mirror(monkeypatch, error, status):
    config = SdbConfig({"mirrors": {"vizier": ["bad.example", "good.example"]}})

    def probe(endpoint, timeout):
        assert timeout == 4
        if "bad.example" in endpoint.endpoint:
            raise RuntimeError("provider wrapper") from error
        return "known public source"

    monkeypatch.setattr(service_health, "_probe", probe)
    results = service_health.check_services(config, ["vizier"], timeout=4)

    assert [r.status for r in results] == [status, "ok"]
    assert results[1].detail == "known public source"
    assert all(r.checked_at.endswith("+00:00") for r in results)


def test_cli_services_check_with_no_database(tmp_path, monkeypatch, capsys):
    config = tmp_path / "sdb.toml"
    config.write_text(
        '[mirrors]\nsimbad = "active.example"\n'
        '[mirrors.check]\nsimbad = ["spare.example"]\n',
    )
    database = tmp_path / "does-not-exist.sqlite"
    common = ["--config", str(config), "--database", str(database)]

    def probe(endpoint, timeout):
        print("dependency chatter")
        if "spare.example" in endpoint.endpoint:
            raise requests.Timeout("read timed out")
        return "expected result"

    monkeypatch.setattr(service_health, "_probe", probe)
    assert main([*common, "services", "check", "simbad", "--json"]) == 1
    captured = capsys.readouterr()
    results = json.loads(captured.out)["checks"]
    assert [r["status"] for r in results] == ["ok", "timeout"]
    assert [r["probe"]["role"] for r in results] == ["primary", "check only"]
    assert "dependency chatter" in captured.err
    assert not database.exists()

    assert main([*common, "services", "check", "simbad"]) == 1
    output = capsys.readouterr().out
    assert "Service" in output and "active.example" in output and "timeout" in output


def test_cli_rejects_invalid_service_settings(tmp_path, capsys):
    config = tmp_path / "sdb.toml"
    config.touch()
    common = ["--config", str(config)]
    assert main([*common, "--offline", "services", "check"]) == 2
    assert "offline mode" in capsys.readouterr().err
    assert main([*common, "services", "check", "unknown"]) == 2
    assert "unknown service" in capsys.readouterr().err
    assert main([*common, "services", "check", "--timeout", "nan"]) == 2
    assert "--timeout" in capsys.readouterr().err
