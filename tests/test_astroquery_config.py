from __future__ import annotations

from astroquery.vizier import Vizier
import pytest
from requests import HTTPError, Response

from sdb_identity.catalogs.adapters.gaia import GaiaDr3Adapter
from sdb_identity.astroquery_config import (
    SIMBAD_SERVER_ENV,
    VIZIER_SERVER_ENV,
    VIZIER_SERVERS_ENV,
    configure_vizier_class,
    configured_vizier_servers,
    configured_simbad_client,
    query_vizier_mirrors,
)
from sdb_identity.external_services import (
    simbad_identifier_url,
    vizier_catalog_url,
    vizier_row_url,
)
from sdb_identity.providers import ProviderBatchSizeError


class FakeSimbadClient:
    server = "default"


class FakeVizierClass:
    VIZIER_SERVER = "default"

    class CONF:
        server = "default"


def test_simbad_server_env_is_applied_to_client(monkeypatch):
    monkeypatch.setenv(SIMBAD_SERVER_ENV, "simbad.harvard.edu")

    client = configured_simbad_client(FakeSimbadClient())

    assert client.server == "simbad.harvard.edu"


def test_vizier_server_env_is_applied_to_supported_class_attrs(monkeypatch):
    monkeypatch.setenv(VIZIER_SERVER_ENV, "vizier.nao.ac.jp")

    configure_vizier_class(FakeVizierClass)

    assert FakeVizierClass.VIZIER_SERVER == "vizier.nao.ac.jp"
    assert FakeVizierClass.CONF.server == "vizier.nao.ac.jp"


def test_gaia_vizier_client_factory_applies_vizier_server_env(monkeypatch):
    monkeypatch.setenv(VIZIER_SERVER_ENV, "vizier.nao.ac.jp")

    client = GaiaDr3Adapter().create_client()

    assert client.VIZIER_SERVER == "vizier.nao.ac.jp"


def test_vizier_ordered_mirror_failover_and_health_circuit(monkeypatch):
    monkeypatch.setenv(
        VIZIER_SERVERS_ENV,
        "https://first.example/viz-bin,second.example",
    )
    attempts = []

    def client_factory(server):
        return server

    def operation(server):
        attempts.append(server)
        if server == "first.example":
            raise TimeoutError("down")
        return "ok"

    assert configured_vizier_servers() == (
        "first.example", "second.example",
    )
    assert query_vizier_mirrors(client_factory, operation) == "ok"
    assert attempts == ["first.example", "second.example"]

    attempts.clear()
    assert query_vizier_mirrors(client_factory, operation) == "ok"
    assert attempts == ["second.example"]


def test_vizier_payload_limit_leaves_mirror_available_for_smaller_request(monkeypatch):
    host = "payload-limit.example"
    monkeypatch.setenv(VIZIER_SERVERS_ENV, host)
    response = Response()
    response.status_code = 413

    def oversized(server):
        assert server == host
        raise HTTPError("payload exceeds limit", response=response)

    with pytest.raises(ProviderBatchSizeError, match="payload exceeds limit"):
        query_vizier_mirrors(str, oversized)
    assert query_vizier_mirrors(str, lambda server: server) == host


def test_browser_links_follow_configured_mirror_urls(monkeypatch):
    monkeypatch.setenv(
        SIMBAD_SERVER_ENV, "https://simbad.idia.ac.za/simbad/sim-tap",
    )
    monkeypatch.setenv(VIZIER_SERVER_ENV, "https://vizier.idia.ac.za/viz-bin")

    assert simbad_identifier_url("HD 1326") == (
        "https://simbad.idia.ac.za/simbad/sim-id?"
        "submit=submit+id&Ident=HD+1326"
    )
    assert vizier_catalog_url("II/328/allwise") == (
        "https://vizier.idia.ac.za/viz-bin/VizieR?"
        "-source=II%2F328%2Fallwise"
    )
    assert vizier_row_url(
        "II/328/allwise", "AllWISE", "J025959.07+000020.3",
    ) == (
        "https://vizier.idia.ac.za/viz-bin/VizieR-5?"
        "-out.add=.&-source=II%2F328%2Fallwise"
        "&AllWISE===J025959.07%2B000020.3"
    )


def test_custom_simbad_mirror_is_added_to_astroquery_allowlist(monkeypatch):
    from astroquery.simbad import Simbad, conf

    server = "simbad.idia.ac.za"
    original = list(conf.servers_list)
    monkeypatch.setenv(SIMBAD_SERVER_ENV, f"https://{server}/simbad")
    try:
        client = configured_simbad_client(Simbad())
        assert client.server == server
        assert server in conf.servers_list
    finally:
        conf.servers_list = original

