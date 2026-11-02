"""Shared snapshot client protocol and the default VizieR client.

Reference-catalog and hierarchy ingestion both fetch full VizieR catalogs plus
their ReadMe, and both accept an injected client so tests can supply fakes.
This module holds the single client protocol and the real VizieR implementation
they share.
"""

from __future__ import annotations

import urllib.request
from typing import Protocol

from .astroquery_config import (
    configured_vizier_client,
    query_vizier_mirrors,
)
from .external_services import vizier_catalog_url


class SnapshotClient(Protocol):
    def fetch_tables(self, catalog: str): ...
    def fetch_readme(self, catalog: str) -> str: ...
    def source_url(self, catalog: str) -> str: ...


class VizierSnapshotClient:
    """Fetch a full VizieR catalog and its ReadMe via astroquery."""

    provider = "vizier"

    @staticmethod
    def source_url(catalog: str) -> str:
        return vizier_catalog_url(catalog)

    def fetch_tables(self, catalog: str):
        from astroquery.vizier import Vizier

        return query_vizier_mirrors(
            lambda server: configured_vizier_client(
                Vizier,
                server=server,
                columns=["**"],
                row_limit=-1,
            ),
            lambda client: client.get_catalogs(catalog),
        )

    def fetch_readme(self, catalog: str) -> str:
        url = f"https://cdsarc.cds.unistra.fr/ftp/{catalog}/ReadMe"
        with urllib.request.urlopen(url, timeout=60) as response:
            return response.read().decode("utf-8")
