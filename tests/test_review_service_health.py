from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient

from sdb_identity.access import UserService
from sdb_identity.cli import main
from sdb_identity.config import SdbConfig
from sdb_identity.review import service_health
from sdb_identity.review.app import create_review_app
from sdb_identity.service_health import ServiceCheck, service_probes


_PATH = "/api/catalogs/service-health"
_TOKEN = {"X-SDB-Token": "test-token"}


def _wait_for_report(client):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        response = client.get(_PATH)
        assert response.status_code == 200
        state = response.json()
        if not state["running"]:
            return state
        sleep(0.01)
    raise AssertionError("service check did not finish")


def test_catalogs_health_checks_run_only_on_request_and_keep_last_result(
    session_factory, monkeypatch,
):
    config = SdbConfig({"mirrors": {"check": {"simbad": ["spare.example"]}}})
    probe = service_probes(config, ["simbad"])[-1]
    entered, finish = Event(), Event()
    calls = []

    def check(received_config):
        calls.append(received_config)
        if len(calls) > 1:
            raise ValueError("test configuration error")
        entered.set()
        assert finish.wait(5), "test service check was never released"
        return (ServiceCheck(
            probe, "timeout", 1.23, "2026-11-28T03:00:00+00:00", "read timed out",
        ),)

    monkeypatch.setattr(service_health, "check_services", check)
    client = TestClient(create_review_app(
        session_factory, service_health_config=config, base_path="/review",
        csrf_token=_TOKEN["X-SDB-Token"],
    ))
    page = client.get("/catalogs")
    assert page.status_code == 200
    assert "Remote services" in page.text
    assert "Check now" in page.text
    assert 'data-url="/review/api/catalogs/service-health"' in page.text
    assert 'data-token="test-token"' in page.text
    initial = client.get(_PATH)
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json() == {
        "running": False, "checked_at": None, "checks": [], "error": None,
    }
    assert client.post(_PATH).status_code == 403
    assert not calls

    try:
        started = client.post(_PATH, headers=_TOKEN)
        assert started.status_code == 202
        assert started.json()["running"]
        assert entered.wait(4)
        assert client.get(_PATH).json()["running"]
        # No second run, and request bodies cannot specify a host.
        repeated = client.post(_PATH, headers=_TOKEN, json={"host": "other.example"})
        assert repeated.status_code == 202
        assert calls == [config]
    finally:
        finish.set()

    report = _wait_for_report(client)
    assert report["checked_at"].endswith("+00:00")
    assert report["checks"][0]["probe"]["role"] == "check only"
    assert report["checks"][0]["status"] == "timeout"
    assert report["checks"][0]["elapsed_seconds"] == 1.23
    assert client.get("/catalogs").status_code == 200
    assert client.get(_PATH).json() == report
    assert calls == [config]

    assert client.post(_PATH, headers=_TOKEN).status_code == 202
    failed = _wait_for_report(client)
    assert failed["error"] == "test configuration error"
    assert failed["checked_at"] == report["checked_at"]
    assert failed["checks"] == report["checks"]


def test_catalogs_health_respects_review_auth(session_factory):
    users = UserService(session_factory)
    users.add("admin", admin=True)
    users.add("viewer")
    client = TestClient(create_review_app(
        session_factory, service_health_config=SdbConfig({}),
        auth_user_header="X-SDF-User",
        auth_session_secret=b"a-shared-session-secret-with-32-bytes",
        csrf_token=_TOKEN["X-SDB-Token"],
    ))
    assert client.get(_PATH, follow_redirects=False).status_code == 303
    assert client.post(_PATH, headers=_TOKEN).status_code == 401
    assert client.post(_PATH, headers={
        **_TOKEN, "X-SDF-User": "viewer",
    }).status_code == 403
    assert client.post(_PATH, headers={"X-SDF-User": "admin"}).status_code == 403
    assert not client.get(_PATH, headers={"X-SDF-User": "admin"}).json()["running"]


def test_catalogs_health_is_not_exposed_when_disabled(session_factory):
    client = TestClient(create_review_app(session_factory))
    assert "Check now" not in client.get("/catalogs").text
    assert client.get(_PATH).status_code == 404
    assert client.post(_PATH, headers=_TOKEN).status_code == 404


def test_review_serve_uses_its_cli_config_for_health_checks(
    session_factory, db_path, tmp_path, monkeypatch,
):
    config_path = tmp_path / "services.toml"
    config_path.write_text('[mirrors.check]\nsimbad = ["spare.example"]\n')
    received = {}

    def serve(_sessions, **kwargs):
        received.update(kwargs)

    monkeypatch.setattr("sdb_identity.review.app.serve_review_ui", serve)
    assert main([
        "--config", str(config_path), "--database", str(db_path),
        "review", "serve", "--all",
    ]) == 0
    assert received["service_health_config"].section("mirrors")["check"] == {
        "simbad": ["spare.example"],
    }
