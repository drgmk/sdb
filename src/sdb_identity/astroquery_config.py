from __future__ import annotations

import os
from threading import Lock
import time
from typing import Any
from urllib.parse import urlsplit

from .progress import remote_request
from .providers import ProviderBatchSizeError

SIMBAD_SERVER_ENV = "SDB_SIMBAD_SERVER"
VIZIER_SERVER_ENV = "SDB_VIZIER_SERVER"
VIZIER_SERVERS_ENV = "SDB_VIZIER_SERVERS"
DEFAULT_VIZIER_SERVER = "vizier.cds.unistra.fr"
VIZIER_FAILURE_COOLDOWN_SECONDS = 120.0


class VizierMirrorError(RuntimeError):
    """Every currently usable configured VizieR mirror failed."""


_vizier_health_lock = Lock()
_vizier_failed_until: dict[str, float] = {}


def configured_simbad_client(client: Any, *, server: str | None = None):
    """Apply SDB astroquery SIMBAD environment settings to a client instance."""

    server = _server_hostname(
        server if server is not None else os.environ.get(SIMBAD_SERVER_ENV)
    )
    if server:
        if hasattr(client, "server"):
            try:
                client.server = server
            except ValueError:
                # Astroquery 0.4.11 validates against a short built-in list,
                # although compatible mirrors such as IDIA expose the same TAP
                # and web paths.  Add an explicitly configured mirror rather
                # than forcing SDB users back to the compiled-in choices.
                try:
                    from astroquery.simbad import conf

                    if server not in conf.servers_list:
                        conf.servers_list.append(server)
                    client.server = server
                except (AttributeError, ImportError, TypeError):
                    raise
        elif hasattr(client, "SIMBAD_MIRROR"):
            client.SIMBAD_MIRROR = server
    return client


def configure_vizier_class(vizier_class: Any) -> None:
    """Apply the primary mirror to an existing Astroquery VizieR object.

    Astroquery binds the default ``vizier_server`` argument when its class is
    imported.  Changing this object is therefore not sufficient for clients
    subsequently constructed with ``Vizier(...)``; use
    :func:`configured_vizier_client` for those clients.
    """

    server = configured_vizier_servers()[0]
    if hasattr(vizier_class, "VIZIER_SERVER"):
        vizier_class.VIZIER_SERVER = server
    conf = getattr(vizier_class, "CONF", None) or getattr(vizier_class, "Conf", None)
    if conf is not None and hasattr(conf, "server"):
        conf.server = server


def configured_vizier_servers(value: str | None = None) -> tuple[str, ...]:
    """Return the ordered, normalized VizieR mirror list.

    ``SDB_VIZIER_SERVERS`` accepts a comma-separated list.  The original
    singular environment variable remains supported and is also what browser
    links use for their primary destination.
    """

    raw = value
    if raw is None:
        raw = os.environ.get(VIZIER_SERVERS_ENV)
    if raw is None:
        raw = os.environ.get(VIZIER_SERVER_ENV)
    values = str(raw or DEFAULT_VIZIER_SERVER).split(",")
    servers = tuple(dict.fromkeys(
        server
        for server in (_server_hostname(item) for item in values)
        if server is not None
    ))
    return servers or (DEFAULT_VIZIER_SERVER,)


def configured_vizier_client(
    vizier_factory: Any,
    *,
    server: str | None = None,
    **kwargs: Any,
):
    """Construct a VizieR client with an explicit mirror hostname."""

    hostname = _server_hostname(server) if server else configured_vizier_servers()[0]
    return vizier_factory(vizier_server=hostname, **kwargs)


def query_vizier_mirrors(client_factory, operation):
    """Run one operation with ordered failover and a small failure circuit.

    A failed mirror is skipped by later provider queries for two minutes.  This
    prevents one CDS outage from adding the full HTTP timeout to 2MASS,
    AllWISE, Gaia, and Tycho in turn.  Once the cooldown expires it is probed
    again automatically.
    """

    now = time.monotonic()
    servers = configured_vizier_servers()
    with _vizier_health_lock:
        available = tuple(
            server for server in servers
            if _vizier_failed_until.get(server, 0.0) <= now
        )
    if not available:
        remaining = []
        with _vizier_health_lock:
            for server in servers:
                delay = max(0.0, _vizier_failed_until.get(server, now) - now)
                remaining.append(f"{server} ({delay:.0f}s cooldown)")
        raise VizierMirrorError(
            "all configured VizieR mirrors are temporarily unavailable: "
            + ", ".join(remaining)
        )

    failures = []
    for server in available:
        try:
            with remote_request(f"VizieR {server}"):
                result = operation(client_factory(server))
        except Exception as error:
            response = getattr(error, "response", None)
            if getattr(response, "status_code", None) in {413, 414}:
                raise ProviderBatchSizeError(f"{server}: {error}") from error
            if isinstance(error, ProviderBatchSizeError):
                raise
            with _vizier_health_lock:
                _vizier_failed_until[server] = (
                    time.monotonic() + VIZIER_FAILURE_COOLDOWN_SECONDS
                )
            failures.append(f"{server}: {error}")
            continue
        with _vizier_health_lock:
            _vizier_failed_until.pop(server, None)
        return result
    raise VizierMirrorError(" | ".join(failures))


def reset_vizier_mirror_health() -> None:
    """Clear process-local mirror health, primarily for tests and diagnostics."""

    with _vizier_health_lock:
        _vizier_failed_until.clear()


def _server_hostname(value: str | None) -> str | None:
    """Accept the hostname form Astroquery wants or a user-friendly URL."""

    if value is None or not str(value).strip():
        return None
    candidate = str(value).strip()
    parsed = urlsplit(
        candidate if "://" in candidate else f"https://{candidate}"
    )
    if not parsed.hostname:
        raise ValueError(f"mirror has no hostname: {candidate!r}")
    if parsed.port is not None:
        return f"{parsed.hostname}:{parsed.port}"
    return parsed.hostname

