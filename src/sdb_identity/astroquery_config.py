from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit


SIMBAD_SERVER_ENV = "SDB_SIMBAD_SERVER"
VIZIER_SERVER_ENV = "SDB_VIZIER_SERVER"


def configured_simbad_client(client: Any):
    """Apply SDB astroquery SIMBAD environment settings to a client instance."""

    server = _server_hostname(os.environ.get(SIMBAD_SERVER_ENV))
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
    """Apply SDB astroquery VizieR environment settings to the Vizier class."""

    server = _server_hostname(os.environ.get(VIZIER_SERVER_ENV))
    if not server:
        return
    if hasattr(vizier_class, "VIZIER_SERVER"):
        vizier_class.VIZIER_SERVER = server
    conf = getattr(vizier_class, "CONF", None) or getattr(vizier_class, "Conf", None)
    if conf is not None and hasattr(conf, "server"):
        conf.server = server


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

