from __future__ import annotations

from astropy.table import Table

from sdb_identity.catalogs.acquisition import CatalogAcquisitionService
from sdb_identity.catalogs.overview import catalog_overview
from sdb_identity.catalogs.registry import (
    CATALOG_PROVIDERS,
    REMOTE_CATALOG_PROVIDERS,
    SNAPSHOT_CATALOG_PROVIDERS,
    build_catalog_adapter,
)
from sdb_identity.reference.store import ReferenceStore
from sdb_identity.service import AddRequest, IdentityService
from tests.test_catalog import FakeCatalog, candidate, measurement


def test_registry_covers_remote_and_snapshot_catalogs():
    assert len(CATALOG_PROVIDERS) == 14
    assert REMOTE_CATALOG_PROVIDERS == ("2mass", "allwise", "gaia_dr3", "tycho2")
    assert set(SNAPSHOT_CATALOG_PROVIDERS) == {
        "gaspar13", "v70a", "iras_psc", "iras_fsc", "hip2", "tdsc",
        "ubvmeans", "paunzen15", "koen10",
        "tldr_pacs",
    }
    assert CATALOG_PROVIDERS["tycho2"].science_tables == (
        "I/259/tyc2", "I/259/suppl_1",
    )
    assert "suppl_2" in CATALOG_PROVIDERS["tycho2"].caveats[0]


def test_registry_constructs_remote_adapter():
    adapter = build_catalog_adapter("gaia_dr3")
    assert adapter.name == "gaia_dr3"


class _GasparClient:
    provider = "test"

    def fetch_tables(self, catalog):
        assert catalog == "J/ApJ/768/25"
        science = Table({
            "Name": ["HD 1"], "_RA": [1.0], "_DE": [2.0],
            "F70": [10.0], "e_F70": [1.0], "r_Age": ["1"],
        })
        science.meta["name"] = "J/ApJ/768/25/table2"
        refs = Table({"Ref": [1], "BibCode": ["example"]})
        refs.meta["name"] = "J/ApJ/768/25/refs"
        return [science, refs]

    def fetch_readme(self, catalog):
        return "Gaspar test ReadMe"

    def source_url(self, catalog):
        return f"https://example.test/{catalog}"


def test_overview_combines_registry_with_reference_state(tmp_path):
    store = ReferenceStore(tmp_path / "reference.sqlite")
    store.fetch("gaspar13", _GasparClient())

    report = catalog_overview(store)
    assert report["provider_count"] == 14
    assert report["remote_count"] == 4
    assert report["snapshot_current_count"] == 1
    gaspar = next(row for row in report["providers"] if row["key"] == "gaspar13")
    assert gaspar["status"] == "current"
    assert gaspar["snapshot"]["row_count"] == 2
    assert gaspar["retained_tables"] == ["J/ApJ/768/25/refs"]


def test_overview_distinguishes_optional_unconfigured_snapshot(tmp_path):
    report = catalog_overview(
        ReferenceStore(tmp_path / "reference.sqlite"),
        enabled_providers=tuple(
            key for key in CATALOG_PROVIDERS if key != "tldr_pacs"
        ),
    )

    tldr = next(
        row for row in report["providers"] if row["key"] == "tldr_pacs"
    )
    assert tldr["status"] == "unconfigured"
    assert tldr["configured"] is False
    assert report["snapshot_unconfigured_count"] == 1
    assert report["snapshot_missing_count"] == 9


def test_overview_distinguishes_stored_data_from_reference_state(
    session_factory,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    CatalogAcquisitionService(session_factory, {
        "2mass": FakeCatalog([
            candidate(measurements=[measurement(), measurement("2MH")]),
        ]),
    }).refresh(target.sdbid, "2mass")

    report = catalog_overview(session_factory=session_factory)
    two_mass = next(
        row for row in report["providers"] if row["key"] == "2mass"
    )
    assert report["stored_current_result_count"] == 1
    assert report["stored_measurement_count"] == 2
    assert two_mass["stored"] == {
        "current_results": 1,
        "measurements": 2,
        "releases": ["fake-2mass"],
    }
