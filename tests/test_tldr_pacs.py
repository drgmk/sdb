from __future__ import annotations

import json

import pytest

from sdb_identity.catalogs.registry import build_catalog_adapter
from sdb_identity.catalogs.types import CatalogQueryContext
from sdb_identity.config import SdbConfig
from sdb_identity.providers import Astrometry
from sdb_identity.reference.store import ReferenceStore
from sdb_identity.reference.tldr_pacs import TldrPacsSnapshotClient
from sdb_identity.reference.tldr_pacs import _mean_position


def _manifest(tmp_path, *, scope="all", base_url="/herschel/"):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "scope": scope,
        "base_url": base_url,
        "catalogue_digest": "a" * 64,
        "content_digest": "b" * 64,
        "photometry_contract": {
            "calibration_uncertainty_included": False,
        },
        "flag_definitions": {"confusion_flag": "test definition"},
        "sources": {
            "fc3755ab62e1cd75d365648b": {
                "key": "fc3755ab62e1cd75d365648b",
                "simbad_name": "HD 218396",
                "simbad_main_id": "HD 218396",
                "aliases": ["HD 218396", "HR 8799", "HIP 114189"],
                "url": "sources/fc3755ab62e1cd75d365648b.html",
                "obsids": ["1342223848", "1342223850"],
                "all_obsids": ["1342223848", "1342223850"],
                "photometry": [{
                    "wav": wavelength,
                    "ra": 346.8697,
                    "de": 21.1340,
                    "final_flux": flux,
                    "final_flux_err": error,
                    "final_flux_kind": "aperture",
                    "classification_flag": 1,
                    "cirrus_flag": 0,
                    "confusion_flag": 1 if wavelength == 160 else 0,
                    "large_offset_flag": 0,
                    "n_flagged": 0,
                    "obsids": obsids,
                } for wavelength, flux, error, obsids in (
                    (70, 0.54, 0.02, ["1342223848"]),
                    (100, 0.69, 0.03, ["1342223850"]),
                    (160, 0.67, 0.04, ["1342223848", "1342223850"]),
                )],
            },
        },
        "observations": {},
    }), encoding="utf-8")
    return path


def test_configured_local_provider_joins_all_only_when_enabled(tmp_path):
    available = ("gaspar13", "tldr_pacs")
    plain = SdbConfig({})
    assert plain.reference_providers(available) == ("gaspar13",)
    assert plain.catalog_providers(available) == ("gaspar13",)

    manifest = _manifest(tmp_path)
    configured = SdbConfig({
        "catalogs": {"tldr_pacs": {"manifest": str(manifest)}},
    })
    assert configured.reference_providers(available) == available
    assert configured.catalog_providers(available) == available


def test_explicit_local_provider_requires_manifest():
    config = SdbConfig({"reference": {"providers": ["tldr_pacs"]}})
    with pytest.raises(ValueError, match="requires"):
        config.reference_providers(("gaspar13", "tldr_pacs"))


def test_tldr_snapshot_rejects_partial_publication(tmp_path):
    client = TldrPacsSnapshotClient(_manifest(tmp_path, scope="subset"))
    with pytest.raises(ValueError, match="scope=all"):
        client.fetch_tables("TLDR/PACS")


def test_tldr_snapshot_groups_photometry_aliases_and_products(tmp_path):
    client = TldrPacsSnapshotClient(
        _manifest(tmp_path), base_url="https://example.test/herschel/"
    )
    store = ReferenceStore(tmp_path / "reference.sqlite")
    fetched = store.fetch("tldr_pacs", client=client)
    assert fetched.row_count == 1

    adapter = build_catalog_adapter("tldr_pacs", reference_store=store)
    candidates = adapter.query(CatalogQueryContext(
        target_id=1,
        sdbid="sdbid-v3-230728.72+210803.3",
        astrometry=Astrometry(
            346.8697, 21.1340, 2000.0, source="test", source_id="test"
        ),
        identifiers=("HR 8799",),
    ))
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.source_id == "fc3755ab62e1cd75d365648b"
    assert candidate.payload["_sdb_association"]["identifier_agreement"] is True
    assert [value.band for value in candidate.measurements] == [
        "PACS70", "PACS100", "PACS160",
    ]
    assert candidate.measurements[0].systematic_error == pytest.approx(0.0108)
    assert candidate.measurements[2].systematic_error == pytest.approx(0.0268)
    assert candidate.measurements[2].blend_state == "blended"
    assert candidate.measurements[2].note1 == (
        "ObsID:1342223848,1342223850"
    )
    assert candidate.provenance[0].access_url == (
        "https://example.test/herschel/"
        "sources/fc3755ab62e1cd75d365648b.html"
    )


def test_tldr_snapshot_uses_manifest_mount_url(tmp_path):
    client = TldrPacsSnapshotClient(_manifest(tmp_path, base_url="/herschel/"))
    table = client.fetch_tables("TLDR/PACS")[0]
    assert table[0]["source_url"] == (
        "/herschel/sources/fc3755ab62e1cd75d365648b.html"
    )


def test_tldr_band_position_mean_wraps_at_ra_zero():
    ra, dec = _mean_position([(359.999, -20.0), (0.001, -20.002)])

    assert min(abs(ra), abs(ra - 360.0)) < 1e-8
    assert dec == pytest.approx(-20.001)
