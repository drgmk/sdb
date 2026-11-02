"""Mirror-aware browser links for external astronomy services.

Query clients and user-facing links deliberately share the existing SDB mirror
environment variables.  Public pages should normally use the relative route
builders below; the HTTP boundary resolves those routes at click time, so a
mirror change does not require rebuilding a page or re-importing provenance.
"""

from __future__ import annotations

import os
from urllib.parse import quote, urlencode, urlsplit

from .astroquery_config import (
    SIMBAD_SERVER_ENV,
    VIZIER_SERVER_ENV,
    configured_vizier_servers,
)


DEFAULT_SIMBAD_SERVER = "simbad.cds.unistra.fr"
DEFAULT_VIZIER_SERVER = "vizier.cds.unistra.fr"


def service_server(value: str | None, *, default: str) -> str:
    """Return a hostname from either a hostname or a configured base URL."""

    candidate = str(value or default).strip()
    if not candidate:
        candidate = default
    parsed = urlsplit(
        candidate if "://" in candidate else f"https://{candidate}"
    )
    if not parsed.hostname:
        raise ValueError(f"external service has no hostname: {candidate!r}")
    if parsed.port is not None:
        return f"{parsed.hostname}:{parsed.port}"
    return parsed.hostname


def simbad_server(value: str | None = None) -> str:
    return service_server(
        value if value is not None else os.environ.get(SIMBAD_SERVER_ENV),
        default=DEFAULT_SIMBAD_SERVER,
    )


def vizier_server(value: str | None = None) -> str:
    if value is None and not os.environ.get(VIZIER_SERVER_ENV):
        return configured_vizier_servers()[0]
    return service_server(
        value if value is not None else os.environ.get(VIZIER_SERVER_ENV),
        default=DEFAULT_VIZIER_SERVER,
    )


def simbad_identifier_url(identifier: str, *, server: str | None = None) -> str:
    query = urlencode({"submit": "submit id", "Ident": str(identifier)})
    return f"https://{simbad_server(server)}/simbad/sim-id?{query}"


def vizier_catalog_url(table_id: str, *, server: str | None = None) -> str:
    query = f"-source={quote(str(table_id), safe='')}"
    return f"https://{vizier_server(server)}/viz-bin/VizieR?{query}"


def vizier_row_url(
    table_id: str,
    identifier_column: str,
    identifier_value: str,
    *,
    server: str | None = None,
) -> str:
    # VizieR's documented filtered-row convention is ``column===value``.
    # Preserve those operator characters while quoting every user/catalog
    # value independently, particularly plus signs in source identifiers.
    query = (
        f"-out.add=.&-source={quote(str(table_id), safe='')}"
        f"&{quote(str(identifier_column), safe='')}==="
        f"{quote(str(identifier_value), safe='')}"
    )
    return f"https://{vizier_server(server)}/viz-bin/VizieR-5?{query}"


def simbad_identifier_route(identifier: str, *, root: str = "") -> str:
    return _route(
        root, "/external/simbad/id",
        {"name": str(identifier)},
    )


def vizier_catalog_route(table_id: str, *, root: str = "") -> str:
    return _route(
        root, "/external/vizier/catalog",
        {"source": str(table_id)},
    )


def vizier_row_route(
    table_id: str,
    identifier_column: str,
    identifier_value: str,
    *,
    root: str = "",
) -> str:
    return _route(
        root, "/external/vizier/row",
        {
            "source": str(table_id),
            "column": str(identifier_column),
            "value": str(identifier_value),
        },
    )


def _route(root: str, path: str, values: dict[str, str]) -> str:
    prefix = str(root or "").rstrip("/")
    return f"{prefix}{path}?{urlencode(values)}"
