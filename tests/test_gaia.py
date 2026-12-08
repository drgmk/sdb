from __future__ import annotations

import pytest
from sqlalchemy import select

from sdb_identity.catalogs.adapters.gaia import (
    GaiaDr3Adapter,
    corrected_bp_rp_excess_factor,
    corrected_bp_rp_excess_sigma,
)
from sdb_identity.catalogs.acquisition import CatalogAcquisitionService
from sdb_identity.catalogs.types import CatalogQueryContext
from sdb_identity.models.catalogs import (
    CatalogRun,
    NormalizedMeasurement,
    RawCatalogRow,
)
from sdb_identity.providers import Astrometry, ProviderError
from sdb_identity.service import AddRequest, IdentityService
from tests.fakes import FakeGaia, astrometry, gaia_candidate


class FakeVizier:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.TIMEOUT = None

    def query_constraints(self, **constraints):
        self.calls.append(constraints)
        return [self.rows] if self.rows else []


def gaia_row(**values):
    row = {
        "Source": "123456789",
        "RA_ICRS": 10.0,
        "DE_ICRS": -20.0,
        "e_RA_ICRS": 0.12,
        "e_DE_ICRS": 0.09,
        "PSS": 0.87,
        "Gmag": 8.1,
        "e_Gmag": 0.001,
        "FG": 123456.0,
        "e_FG": 12.0,
        "o_Gmag": 210,
        "BPmag": 8.4,
        "e_BPmag": 0.002,
        "FBP": 65432.0,
        "e_FBP": 15.0,
        "o_BPmag": 24,
        "NBPcont": 1,
        "NBPblend": 2,
        "RPmag": 7.7,
        "e_RPmag": 0.002,
        "FRP": 98765.0,
        "e_FRP": 14.0,
        "o_RPmag": 25,
        "NRPcont": 0,
        "NRPblend": 0,
        "E(BP/RP)": 1.19,
    }
    row.update(values)
    return row


def test_gaia_row_preserves_fluxes_and_normalizes_native_magnitudes():
    candidate = GaiaDr3Adapter.parse_row(gaia_row())
    assert candidate.source_id == "123456789"
    assert [value.band for value in candidate.measurements] == [
        "GAIA.G", "GAIA.BP", "GAIA.RP",
    ]
    assert [value.value for value in candidate.measurements] == [8.1, 8.4, 7.7]
    assert candidate.payload["FBP"] == 65432.0
    assert "flux:65432 e-/s" in candidate.measurements[1].note1
    assert candidate.measurements[1].quality == "n_obs=24;n_cont=1;n_blend=2"
    assert candidate.measurements[1].blend_state == "blended"
    assert candidate.measurements[1].blend_reason == "provider_flagged"
    assert candidate.measurements[1].excluded is False
    assert [value.systematic_error for value in candidate.measurements] == [
        0.01, 0.01, 0.01,
    ]
    review = candidate.payload["_sdb_review"]
    assert review["fields"] == [{
        "key": "single_star_probability",
        "label": "single-star probability",
        "value": 0.87,
        "unit": None,
        "source_column": "PSS",
    }]
    assert review["position_uncertainty"]["major_arcsec"] == 0.00012


def test_gaia_corrected_bp_rp_excess_uses_published_piecewise_fit():
    assert corrected_bp_rp_excess_factor(0.0, 1.154360) == 0.0
    assert corrected_bp_rp_excess_factor(0.5, 1.179314875) == 0.0
    assert corrected_bp_rp_excess_factor(4.0, 1.61972) == 0.0
    assert corrected_bp_rp_excess_factor(-1.01, 1.0) is None
    assert corrected_bp_rp_excess_factor(7.01, 1.0) is None
    assert corrected_bp_rp_excess_sigma(8.0) == pytest.approx(0.0060567028)


def test_gaia_excludes_only_bp_rp_for_five_sigma_corrected_excess():
    candidate = GaiaDr3Adapter.parse_row(gaia_row(**{"E(BP/RP)": 1.50}))
    by_band = {value.band: value for value in candidate.measurements}

    assert by_band["GAIA.G"].excluded is False
    assert by_band["GAIA.BP"].excluded is True
    assert by_band["GAIA.RP"].excluded is True
    assert "5 sigma" in by_band["GAIA.BP"].exclusion_reason
    assert "C*:" in by_band["GAIA.BP"].note2


def test_gaia_does_not_apply_corrected_excess_cut_to_saturated_bright_source():
    candidate = GaiaDr3Adapter.parse_row(gaia_row(
        Gmag=3.9,
        **{"E(BP/RP)": 1.50},
    ))
    assert not any(value.excluded for value in candidate.measurements)


def test_gaia_missing_band_is_not_normalized():
    candidate = GaiaDr3Adapter.parse_row(gaia_row(BPmag=None))
    assert [value.band for value in candidate.measurements] == ["GAIA.G", "GAIA.RP"]


def test_gaia_query_uses_established_source_id_not_a_cone():
    client = FakeVizier([gaia_row()])
    adapter = GaiaDr3Adapter()
    adapter.create_client = lambda server=None: client
    context = CatalogQueryContext(
        1,
        "target",
        Astrometry(10, -20, 2016, source="input"),
        ("HD 1", "Gaia DR3 123456789"),
    )
    candidates = adapter.query(context)
    assert [value.source_id for value in candidates] == ["123456789"]
    assert client.calls == [{"catalog": "I/355/gaiadr3", "Source": "123456789"}]
    provenance = candidates[0].provenance[0]
    assert provenance.table_id == "I/355/gaiadr3"
    assert provenance.identifier_column == "Source"
    assert provenance.identifier_value == "123456789"
    assert provenance.access_url.endswith(
        "I%2F355%2Fgaiadr3&Source===123456789"
    )


def test_gaia_query_prefers_identifier_over_conflicting_astrometric_source_id():
    adapter = GaiaDr3Adapter()
    context = CatalogQueryContext(
        1,
        "target",
        Astrometry(10, -20, 2016, source="gaia_dr3", source_id="999999999"),
        ("HD 1", "Gaia DR3 123456789", "Gaia DR3 999999999"),
    )

    assert adapter.source_id(context) == "123456789"


def test_gaia_query_without_an_established_source_id_is_no_match():
    client = FakeVizier([gaia_row()])
    adapter = GaiaDr3Adapter()
    adapter.create_client = lambda server=None: client
    context = CatalogQueryContext(
        1, "target", Astrometry(10, -20, 2016), ("HD 1",)
    )
    assert adapter.query(context) == []
    assert client.calls == []


def test_gaia_query_falls_back_to_esa_after_vizier_failure():
    adapter = GaiaDr3Adapter()
    context = CatalogQueryContext(
        1, "target", Astrometry(10, -20, 2016),
        ("Gaia DR3 123456789",),
    )
    expected = adapter.parse_row(gaia_row())

    def failed_vizier(source_id):
        raise ProviderError("VizieR unavailable", transient=True)

    adapter._query_vizier = failed_vizier
    adapter._query_esa = lambda source_id: [expected]

    assert adapter.query(context) == [expected]


def test_gaia_esa_row_maps_archive_columns_to_shared_parser():
    mapped = GaiaDr3Adapter._esa_row({
        "source_id": 123456789,
        "ra": 10.0,
        "dec": -20.0,
        "ra_error": 0.12,
        "dec_error": 0.09,
        "phot_g_mean_mag": 8.1,
        "phot_g_mean_flux": 1000.0,
        "phot_g_mean_flux_error": 10.0,
        "phot_g_n_obs": 50,
        "phot_bp_mean_mag": 8.4,
        "phot_bp_mean_flux": 500.0,
        "phot_bp_mean_flux_error": 10.0,
        "phot_bp_n_obs": 20,
        "phot_bp_n_contaminated_transits": 1,
        "phot_bp_n_blended_transits": 2,
        "phot_rp_mean_mag": 7.7,
        "phot_rp_mean_flux": 700.0,
        "phot_rp_mean_flux_error": 10.0,
        "phot_rp_n_obs": 20,
        "phot_rp_n_contaminated_transits": 0,
        "phot_rp_n_blended_transits": 0,
        "bp_rp": 0.7,
        "phot_bp_rp_excess_factor": 1.19,
    })
    candidate = GaiaDr3Adapter.parse_row(mapped)

    assert candidate.source_id == "123456789"
    assert [value.band for value in candidate.measurements] == [
        "GAIA.G", "GAIA.BP", "GAIA.RP",
    ]
    assert candidate.measurements[0].error == pytest.approx(0.01085736)
    assert candidate.measurements[1].blend_state == "blended"


def test_gaia_query_many_uses_bounded_vizier_source_id_lookups():
    client = FakeVizier([gaia_row()])
    adapter = GaiaDr3Adapter()
    adapter.create_client = lambda server=None: client
    contexts = (
        CatalogQueryContext(
            7, "with-gaia", Astrometry(10, -20, 2016),
            ("Gaia DR3 123456789",),
        ),
        CatalogQueryContext(
            8, "without-gaia", Astrometry(20, -30, 2016), ("HD 2",),
        ),
    )

    result = adapter.query_many(contexts)

    assert [candidate.source_id for candidate in result[7]] == ["123456789"]
    assert result[8] == []
    assert client.calls == [{"catalog": "I/355/gaiadr3", "Source": "123456789"}]
    provenance = result[7][0].provenance[0]
    assert provenance.service == "VizieR"
    assert provenance.table_id == "I/355/gaiadr3"
    assert "gea.esac" not in provenance.access_url
    assert provenance.access_url.endswith(
        "I%2F355%2Fgaiadr3&Source===123456789"
    )


def test_failed_gaia_query_does_not_drain_queued_targets():
    adapter = GaiaDr3Adapter()
    calls = []

    def unavailable(context):
        calls.append(context.target_id)
        raise ProviderError("both endpoints unavailable", transient=True)

    adapter.query = unavailable
    contexts = tuple(
        CatalogQueryContext(
            index, f"target-{index}", Astrometry(10, -20, 2016),
            (f"Gaia DR3 {100 + index}",),
        )
        for index in range(100)
    )
    with pytest.raises(ProviderError, match="both endpoints unavailable"):
        adapter.query_many(contexts)
    assert 0 < len(calls) <= adapter.query_many_workers


def test_gaia_refresh_reuses_identity_source_and_stores_photometry(session_factory):
    identity_gaia = FakeGaia([
        gaia_candidate(
            "123456789",
            astrometry(10, -20, epoch=2016, source="gaia_dr3"),
        )
    ])
    target = IdentityService(session_factory, gaia=identity_gaia).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    client = FakeVizier([gaia_row()])
    adapter = GaiaDr3Adapter()
    adapter.create_client = lambda server=None: client
    result = CatalogAcquisitionService(session_factory, {"gaia_dr3": adapter}).refresh(
        target.sdbid, "gaia_dr3"
    )
    assert (result.status, result.selected_source_id, result.measurement_count) == (
        "match", "123456789", 3,
    )
    with session_factory() as session:
        run = session.scalar(select(CatalogRun))
        raw = session.scalar(select(RawCatalogRow))
        measurements = list(session.scalars(
            select(NormalizedMeasurement).order_by(NormalizedMeasurement.id)
        ))
        assert run.provider == "gaia_dr3"
        assert raw.score == 1.0
        assert [value.band for value in measurements] == [
            "GAIA.G", "GAIA.BP", "GAIA.RP",
        ]
