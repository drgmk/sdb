"""Small, read-only probes of the remote catalogue paths used by SDB."""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
import re
from time import monotonic

import requests

from .astroquery_config import (
    SIMBAD_SERVER_ENV,
    VIZIER_SERVER_ENV,
    VIZIER_SERVERS_ENV,
    configured_vizier_servers,
)
from .config import SdbConfig
from .external_services import service_server


# One public, isolated source shared by the probes. No local data is sent.
_STAR = "HD 661"
_RA, _DEC = 2.660697, -73.224371  # Epoch 2000; within both small cones.
_GAIA_ID = "4689416169049079424"
_2MASS_ID = "00103851-7313278"
_CDS_CATALOG = "I/311"

OPERATIONS = {
    "simbad": ("SIMBAD identifier + aliases", "/simbad/sim-tap/sync"),
    "vizier": ("Gaia DR3 cone", "/viz-bin/votable"),
    "irsa": ("2MASS PSC cone", "/TAP/sync"),
    "cds": ("Hipparcos bulk ReadMe", f"/ftp/{_CDS_CATALOG}/ReadMe"),
}


@dataclass(frozen=True)
class ServiceProbe:
    service: str
    endpoint: str
    role: str
    operation: str


@dataclass(frozen=True)
class ServiceCheck:
    probe: ServiceProbe
    status: str
    elapsed_seconds: float
    checked_at: str
    detail: str


class MissingProbeData(RuntimeError):
    """The service responded, but the known public source was not returned."""


class UnexpectedProbeResponse(RuntimeError):
    """The service returned a response that was not usable catalogue data."""


def _hosts(value: object, setting: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(
        isinstance(host, str) and host.strip() for host in value
    ):
        raise ValueError(f"{setting} must be a hostname or an array of hostnames")
    return tuple(dict.fromkeys(service_server(host, default="") for host in value))


def service_probes(
    config: SdbConfig, services: Iterable[str] = (),
) -> tuple[ServiceProbe, ...]:
    """Combine effective runtime endpoints and optional check-only hosts."""
    selected = tuple(dict.fromkeys(services)) or tuple(OPERATIONS)
    unknown = sorted(set(selected) - set(OPERATIONS))
    if unknown:
        raise ValueError(f"unknown service(s): {', '.join(unknown)}")

    mirrors = config.section("mirrors")
    candidates = mirrors.get("check", {})
    if not isinstance(candidates, dict):
        raise ValueError("[mirrors.check] must be a table")
    unknown = sorted(set(candidates) - set(OPERATIONS))
    if unknown:
        raise ValueError(f"unknown [mirrors.check] service(s): {', '.join(unknown)}")

    result = []
    for service in selected:
        operation, suffix = OPERATIONS[service]
        configured = _hosts(mirrors.get(service), f"mirrors.{service}") if (
            service in {"simbad", "vizier"}
        ) else ()
        if service == "simbad":
            from astroquery.simbad import conf

            override = os.environ.get(SIMBAD_SERVER_ENV)
            hosts = _hosts(override, SIMBAD_SERVER_ENV) or configured
            primary = hosts[0] if hosts else conf.server
            runtime = ((_endpoint(primary, suffix), "primary"),)
        elif service == "vizier":
            override = os.environ.get(VIZIER_SERVERS_ENV) or os.environ.get(VIZIER_SERVER_ENV)
            hosts = configured_vizier_servers(override or ",".join(configured))
            runtime = tuple(
                (_endpoint(host, suffix), "primary" if index == 0 else "fallback")
                for index, host in enumerate(hosts)
            )
        elif service == "irsa":
            from astroquery.ipac.irsa import conf

            backend = os.environ.get("SDB_2MASS_BACKEND", "").lower()
            role = "primary" if backend == "irsa" else "fallback"
            runtime = ((conf.tap_url.rstrip("/") + "/sync", role),)
        else:
            from .reference.store import CdsBulkSnapshotClient

            runtime = ((CdsBulkSnapshotClient.source_url(_CDS_CATALOG) + "ReadMe", "primary"),)

        check_only = _hosts(candidates.get(service), f"mirrors.check.{service}")
        endpoints = dict(runtime)
        for host in (*configured, *check_only):
            endpoints.setdefault(_endpoint(host, suffix), "check only")
        result.extend(
            ServiceProbe(service, endpoint, role, operation)
            for endpoint, role in endpoints.items()
        )
    return tuple(result)


def _endpoint(host: str, suffix: str) -> str:
    return f"https://{host}{suffix}"


def _probe(probe: ServiceProbe, timeout: float) -> str:
    from urllib.parse import urlsplit

    if probe.service == "simbad":
        from .live_providers import AstroquerySimbad
        from .simbad_transport import SimbadTapTransport, identifier_key

        provider = AstroquerySimbad(transport=SimbadTapTransport(
            timeout, server=urlsplit(probe.endpoint).netloc,
        ))
        result = provider.resolve_name(_STAR)
        if result is not None and any(
            identifier_key(name) == identifier_key(f"2MASS J{_2MASS_ID}")
            for name in result.identifiers
        ):
            return f"{_STAR} and aliases"
        raise MissingProbeData(f"{_STAR} or expected 2MASS alias missing")

    if probe.service == "cds":
        with requests.get(probe.endpoint, timeout=timeout, stream=True) as response:
            response.raise_for_status()
            header = next(response.iter_content(chunk_size=4096), b"")
        if header.lstrip().startswith(b"<") or _CDS_CATALOG.encode() not in header:
            raise UnexpectedProbeResponse(f"expected CDS catalogue {_CDS_CATALOG} ReadMe")
        return f"{_CDS_CATALOG} ReadMe"

    import astropy.units as u
    from astropy.coordinates import SkyCoord

    coordinate = SkyCoord(_RA * u.deg, _DEC * u.deg, frame="icrs")
    if probe.service == "vizier":
        from astroquery.vizier import Vizier

        from .astroquery_config import configured_vizier_client
        from .live_providers import AstroqueryGaia

        client = configured_vizier_client(
            Vizier, server=urlsplit(probe.endpoint).netloc,
            columns=["Source", "RA_ICRS", "DE_ICRS", "Plx", "pmRA", "pmDE", "RV", "+_r"],
            row_limit=10,
        )
        client.TIMEOUT = timeout
        tables = client.query_region(
            coordinate, radius=10 * u.arcsec, catalog=AstroqueryGaia.catalog,
            cache=False,
        )
        if tables and any(
            AstroqueryGaia.parse_row(row).source_id == _GAIA_ID for row in tables[0]
        ):
            return f"Gaia DR3 {_GAIA_ID}"
        raise MissingProbeData(f"Gaia DR3 {_GAIA_ID} missing")

    from astroquery.ipac.irsa.core import IrsaClass

    from .catalogs.adapters.twomass import TwoMassAdapter
    from .simbad_transport import set_http_timeout

    with requests.Session() as session:
        client = IrsaClass()
        client.tap_url = probe.endpoint.removesuffix("/sync")
        client._session = session
        set_http_timeout(client, timeout)
        table = client.query_region(
            coordinate, catalog=TwoMassAdapter.irsa_catalog, radius=10 * u.arcsec,
            columns="designation,ra,dec",
        )
    if any(TwoMassAdapter.parse_row(row).source_id == _2MASS_ID for row in table):
        return f"2MASS J{_2MASS_ID}"
    raise MissingProbeData(f"2MASS J{_2MASS_ID} missing")


def _exception_chain(error: Exception) -> list[BaseException]:
    chain: list[BaseException] = [error]
    while cause := chain[-1].__cause__ or chain[-1].__context__:
        if cause in chain:
            break
        chain.append(cause)
    return chain


def _failure_status(chain: list[BaseException]) -> str:
    if any(isinstance(value, MissingProbeData) for value in chain):
        return "missing_expected_data"
    if any(isinstance(value, UnexpectedProbeResponse) for value in chain):
        return "unexpected_response"
    http_codes = {
        value.response.status_code
        for value in chain
        if isinstance(value, requests.HTTPError) and value.response is not None
    }
    message = " ".join(str(value) for value in chain).casefold()
    if 429 in http_codes or "too many requests" in message or re.search(r"\b429\b", message):
        return "rate_limited"
    if any(isinstance(value, TimeoutError | requests.Timeout) for value in chain) or (
        "timed out" in message or "timeout" in message
    ):
        return "timeout"
    if any(isinstance(value, requests.HTTPError) for value in chain) or re.search(
        r"\b(?:http|status(?: code)?|code)\s+[45]\d\d\b", message
    ):
        return "http_error"
    if any(isinstance(value, requests.ConnectionError) for value in chain) or (
        "connection failed" in message or "failed to resolve" in message
    ):
        return "network_error"
    return "unexpected_response"


def _check(probe: ServiceProbe, timeout: float) -> ServiceCheck:
    started = monotonic()
    try:
        detail = _probe(probe, timeout)
    except Exception as error:
        chain = _exception_chain(error)
        status = _failure_status(chain)
        detail = " ".join(str(error).split()) or type(error).__name__
        inner = " ".join(str(chain[-1]).split())
        if inner and inner not in detail:
            detail += f": {inner}"
    else:
        status = "ok"
    return ServiceCheck(
        probe, status, round(monotonic() - started, 3),
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        " ".join(detail.split())[:300],
    )


def check_services(
    config: SdbConfig, services: Iterable[str] = (), *, timeout: float = 8,
) -> tuple[ServiceCheck, ...]:
    """Check each endpoint independently and return in configuration order."""
    if not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise ValueError("--timeout must be greater than zero and at most 60 seconds")
    probes = service_probes(config, services)
    # Keep per-host operations serial; different hostnames can be tested together.
    by_host: dict[str, list[ServiceProbe]] = {}
    for probe in probes:
        host = probe.endpoint.split("/", 3)[2]
        by_host.setdefault(host, []).append(probe)

    def check_host(items: list[ServiceProbe]) -> list[ServiceCheck]:
        return [_check(probe, timeout) for probe in items]

    with ThreadPoolExecutor(max_workers=4) as pool:
        checked = {
            result.probe: result
            for group in pool.map(check_host, by_host.values()) for result in group
        }
    return tuple(checked[probe] for probe in probes)
