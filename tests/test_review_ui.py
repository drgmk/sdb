from __future__ import annotations

from threading import Event
from time import monotonic, sleep
from urllib.parse import quote

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from sdb_identity.catalogs.adapters.allwise import AllWiseAdapter
from sdb_identity.access import UserService
from sdb_identity.catalogs.acquisition import CatalogAcquisitionService
from sdb_identity.catalogs.types import CatalogCandidate, MeasurementValue
from sdb_identity.cli import main, parser
from sdb_identity.catalogs.decisions import CatalogDecisionService
from sdb_identity.catalogs.normalization import CatalogNormalizationService
from sdb_identity.models.catalogs import (
    CatalogDetection,
    CatalogResultDecision,
    CatalogTargetAssociationAction,
    NormalizedMeasurement,
    RawCatalogRow,
)
from sdb_identity.models.identity import ExternalIdentifier
from sdb_identity.models.hierarchy import TargetLifecycleAction
from sdb_identity.models.photometry import (
    MeasurementEligibilityAction,
    MeasurementTargetAssociation,
)
from sdb_identity.models.metadata import MetadataRun, SimbadMetadata
from sdb_identity.package_export import PackageExportSummary
from sdb_identity.providers import ProviderError, SimbadNeighbour
from sdb_identity.photometry.assignments import assign_measurement_target
from sdb_identity.review.app import create_review_app, serve_review_ui
from sdb_identity.review.dashboard import review_dashboard_report
from sdb_identity.review.dashboard_cache import ReviewDashboardCache
from sdb_identity.samples.service import SampleService
from sdb_identity.identifiers import normalize_identifier
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spectra import SpectralService
from sdb_identity.models.spectra import SpectralAsset
from sdb_identity.spectra.spitzer import (
    discover_spitzer_observations,
    index_spitzer_observation_log,
)
from sdb_identity.update import UpdateItem, UpdateSummary
from tests.fakes import FakeSimbad, astrometry, simbad_result
from tests.test_review_actions import _wise_measurements
from tests.test_catalog import FakeCatalog, candidate
from tests.test_system_expansion import _root_with_metadata
from tests.test_system_photometry_foundation import _configured_system
from tests.test_spectra_spitzer import HEADER as SPITZER_HEADER, _line as spitzer_line


def _wait_for_queue(client, **kwargs):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get("/api/readiness/status", **kwargs)
        assert response.status_code == 200
        state = response.json()["state"]
        if state == "ready":
            return
        assert state != "error"
        sleep(0.01)
    raise AssertionError("queue did not finish")


def test_review_ui_lazily_lists_spectral_products(session_factory, tmp_path):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    spectrum = tmp_path / "spectrum.csv"
    spectrum.write_text("5,1,0.1\n10,2,0.2\n20,1,0.1\n", encoding="utf-8")
    SpectralService(session_factory, tmp_path / "assets").import_file(
        spectrum,
        provider="local",
        release="test",
        product_key="one",
        source_id="spectrum one",
        format="csv",
        observation_target=target.sdbid,
        contributors=[target.sdbid],
        actor="test",
        instrument="test spectrograph",
    )
    client = TestClient(create_review_app(
        session_factory,
        all_targets=True,
        asset_root=tmp_path / "assets",
    ))

    page = client.get(f"/target/{target.sdbid}")
    assert page.status_code == 200
    assert '>Spectra 1</button>' in page.text
    assert 'id="spectra-dialog"' in page.text
    assert "loadSpectralProducts" in page.text

    response = client.get(f"/api/target/{target.sdbid}/spectra")
    assert response.status_code == 200
    product = response.json()["products"][0]
    assert product["source_id"] == "spectrum one"
    assert product["target_name"] is None
    assert product["observed_at"] is None
    assert product["contributors"] == [target.sdbid]
    assert product["segments"][0]["key"] == "spectrum"
    assert product["segments"][0]["contributors_inherited"] is True

    preview = client.post("/api/spectra/preview", json={
        "action": "include_segment",
        "product_id": product["product_id"],
        "segment": "spectrum",
        "included": False,
    })
    assert preview.status_code == 200
    assert preview.json()["has_changes"] is True
    assert preview.json()["suggested_reason"]
    applied = client.post("/api/spectra/apply", json={
        "action": "include_segment",
        "product_id": product["product_id"],
        "segment": "spectrum",
        "included": False,
        "actor": "browser reviewer",
        "reason": preview.json()["suggested_reason"],
        "state_token": preview.json()["state_token"],
    })
    assert applied.status_code == 200
    refreshed = client.get(f"/api/target/{target.sdbid}/spectra").json()
    segment = refreshed["products"][0]["segments"][0]
    assert segment["included"] is False
    assert segment["eligibility_inherited"] is False

    sky = client.get(f"/target/{target.sdbid}/sky")
    assert sky.status_code == 200
    assert "spectrum one" in sky.text


def test_review_ui_lists_retained_spitzer_candidates_without_fake_products(
    session_factory, tmp_path,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=15, dec_deg=-20)
    )
    log = tmp_path / "spitzer_obslog.txt"
    log.write_text(
        SPITZER_HEADER + spitzer_line(
            target="HD_123",
            ra="01:00:00.00",
            dec="-20:00:00.00",
            aor=5362176,
        ),
        encoding="latin-1",
    )
    index_spitzer_observation_log(session_factory, log)
    discover_spitzer_observations(session_factory, target.sdbid)
    client = TestClient(create_review_app(session_factory, all_targets=True))

    page = client.get(f"/target/{target.sdbid}")
    assert page.status_code == 200
    assert ">Spectra 0 · 1 candidate</button>" in page.text
    assert "Spitzer observation candidates" in page.text

    payload = client.get(f"/api/target/{target.sdbid}/spectra").json()
    assert payload["products"] == []
    assert payload["spitzer_discovery"]["candidate_count"] == 1
    observation = payload["spitzer_discovery"]["observations"][0]
    assert observation["aor_key"] == 5362176
    assert observation["product_ids"] == []

    refreshed = client.post("/api/spectra/discover-spitzer", json={
        "target": target.sdbid,
        "radius_arcsec": 6,
    })
    assert refreshed.status_code == 200
    assert refreshed.json()["candidate_count"] == 1
    assert refreshed.json()["run_id"] != payload["spitzer_discovery"]["run_id"]


def test_review_ui_flags_included_spectrum_without_asset(
    session_factory, tmp_path,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    spectrum = tmp_path / "spectrum.csv"
    spectrum.write_text("5,1,0.1\n10,2,0.2\n", encoding="utf-8")
    imported = SpectralService(
        session_factory, tmp_path / "assets",
    ).import_file(
        spectrum,
        provider="local",
        release="test",
        product_key="missing-asset",
        source_id="spectrum missing asset",
        format="csv",
        observation_target=target.sdbid,
        contributors=[target.sdbid],
        actor="test",
        instrument="test spectrograph",
    )
    with session_factory.begin() as session:
        session.delete(session.get(SpectralAsset, imported.asset_id))

    client = TestClient(create_review_app(session_factory, all_targets=True))
    page = client.get(f"/target/{target.sdbid}")
    assert page.status_code == 200
    assert 'id="spectra-products" class="needs-attention"' in page.text
    assert "complete spectrum: attach the spectral asset" in page.text

    report = review_dashboard_report(session_factory, all_targets=True)
    row = next(value for value in report["rows"] if value["sdbid"] == target.sdbid)
    assert row["classification"] == "spectral_product_review"
    assert row["spectral_review"][0]["issues"] == ["missing_asset"]


def test_catalog_overview_routes_are_structured_and_expandable(session_factory):
    client = TestClient(create_review_app(session_factory))

    response = client.get("/api/catalogs")
    assert response.status_code == 200
    assert response.json()["provider_count"] == 14
    assert response.json()["remote_count"] == 4
    assert response.json()["stored_current_result_count"] == 0
    assert response.json()["stored_measurement_count"] == 0

    page = client.get("/catalogs")
    assert page.status_code == 200
    assert "Catalog providers" in page.text
    assert "class='catalog-provider'" in page.text
    assert "queried on demand" in page.text
    assert "local snapshots" in page.text
    assert "Expand a provider for matching" in page.text
    assert "Component handling" in page.text
    assert "I/259/suppl_2 is retained" in page.text


def test_review_ui_queue_preview_and_apply(session_factory, monkeypatch):
    monkeypatch.setenv("SDB_ACTOR", "browser reviewer")
    system, component_a, component_b = _configured_system(session_factory)
    with session_factory() as session:
        for index, (target, main_id) in enumerate((
            (system, "HD TEST AB"),
            (component_a, "HD TEST A"),
            (component_b, "HD TEST B"),
        ), start=1):
            run = MetadataRun(
                target_id=target.target_id,
                provider="simbad",
                release="test",
                status="match",
                is_current=True,
                query_identifier=main_id,
                candidate_count=1,
            )
            session.add(run)
            session.flush()
            session.add(SimbadMetadata(
                run_id=run.id,
                target_id=target.target_id,
                oid=index,
                main_id=main_id,
                ra_deg=10,
                dec_deg=-20,
            ))
            if index == 1:
                session.add(ExternalIdentifier(
                    target_id=target.target_id,
                    value=main_id,
                    normalized_value=normalize_identifier(main_id),
                    source="simbad_metadata",
                ))
        session.commit()
    measurements = _wise_measurements(session_factory, system)
    for measurement in measurements:
        assign_measurement_target(
            session_factory,
            measurement.id,
            system.sdbid,
            role="composite_scope",
            method="fixture",
            actor="test",
            reason="current composite scope",
        )
    samples = SampleService(session_factory)
    samples.create("review-ui")
    samples.add(
        "review-ui", system.sdbid, actor="test", reason="UI fixture",
    )

    client = TestClient(create_review_app(session_factory, sample="review-ui"))
    _wait_for_queue(client)
    queue = client.get("/")
    assert queue.status_code == 200
    assert system.sdbid in queue.text
    assert "<th>SIMBAD name</th><th><code>sdb</code> ID</th>" in queue.text
    assert "<th>providers</th>" in queue.text
    assert "<th>providers/bands</th>" not in queue.text
    assert ">HD TEST AB</a>" in queue.text
    assert f"<code>{system.sdbid}</code></a></td>" in queue.text
    assert "allwise: WISE3P4" not in queue.text

    workspace = client.get(f"/target/{system.sdbid}")
    assert workspace.status_code == 200
    assert "WISE3P4" in workspace.text
    assert "WISE22" in workspace.text
    assert "class='composite-scope' checked" in workspace.text
    assert "Measurement applies to the combined system" in workspace.text
    assert "System target" in workspace.text
    assert f'src="/target/{system.sdbid}/sky"' in workspace.text
    assert "SDB_RAW_ROW_DETECTIONS" in workspace.text
    assert str(measurements[0].raw_row_id) in workspace.text
    assert "sdb-review-selection" in workspace.text
    assert "Decide target role" not in workspace.text
    assert "Change target role" in workspace.text
    assert "class='external-resource'" not in workspace.text
    assert 'class="target-actions ' in workspace.text
    assert '<summary>Actions</summary>' in workspace.text
    assert "Physical / fitted model" in workspace.text
    assert "Composite / measurement scope" in workspace.text
    assert ".drawer-open .live-workspace iframe" in workspace.text
    assert "document.body.classList.toggle('drawer-open',reviewDrawerVisible)" in workspace.text
    assert "drawer.hidden=!reviewDrawerVisible" in workspace.text
    assert "drawer.hidden=false" not in workspace.text
    assert "sdb-review-drawer-toggle" in workspace.text
    assert "sdb-review-drawer-state" in workspace.text
    assert "sessionStorage.getItem('sdb-review-tools-visible')" in workspace.text
    assert 'id="relatives-dialog"' in workspace.text
    assert "renderHumanSummary" in workspace.text
    assert "/api/relatives/preview" in workspace.text
    assert "Preview include/exclude" in workspace.text
    assert "Fit include/exclude preview" in workspace.text
    assert "Included in fit" in workspace.text
    assert "Exclude from fit" in workspace.text
    assert "Leave unchanged" not in workspace.text
    assert "included · included" not in workspace.text
    assert 'class="preview-grid"' in workspace.text
    assert 'class="drawer-actions"' in workspace.text
    assert "--drawer-width:min(420px,38vw)" in workspace.text
    assert "/api/eligibility/preview" in workspace.text
    assert "/api/catalog-association/preview" in workspace.text
    assert "Accept for this target" in workspace.text
    assert "Reject for this target" in workspace.text
    assert 'id="actor" value="browser reviewer"' in workspace.text
    assert "localStorage.getItem('sdb-review-actor')" in workspace.text
    assert "rememberActor(document.getElementById('actor').value)" in workspace.text
    assert "confirm(" not in workspace.text
    assert "prefillReason('reason',currentPreview)" in workspace.text
    assert 'placeholder="Preview suggests a reason"' in workspace.text
    assert "<code>HD TEST A</code> (physical)" in workspace.text
    assert "<code>HD TEST B</code> (physical)" in workspace.text
    assert 'id="catalog-coverage-dialog"' in workspace.text
    assert "/api/catalog-coverage/preview" in workspace.text
    assert 'id="nearby-import-dialog"' in workspace.text
    assert "/api/nearby-import/search" in workspace.text
    assert "/api/nearby-import/apply" in workspace.text

    sky = client.get(f"/target/{system.sdbid}/sky?radius=42")
    assert sky.status_code == 200
    assert 'src="/assets/plotly.min.js"' in sky.text
    assert "plotly.js v" not in sky.text
    assert sky.text.count('class="external-resource"') == 7
    assert 'aria-label="External target resources"' in sky.text
    assert "/external/simbad/id?name=HD+TEST+AB" in sky.text
    assert "https://cdsportal.u-strasbg.fr/?target=10.0+-20.0" in sky.text
    assert "cassis.sirtf.com/atlas/cgi/radec.py?ra=10.0" in sky.text
    assert "locstr=10.0%2C-20.0" in sky.text
    assert "WorldPt=10.0%3B-20.0%3BEQ_J2000" in sky.text
    assert "searchQuery=10.0%2C-20.0" in sky.text
    assert "hips=AllWISE+color" in sky.text
    assert '<body class="embedded">' in sky.text
    assert '"radius_arcsec": 42.0' in sky.text
    assert 'id="system-context-radius-form"' in sky.text
    assert 'id="system-context-radius"' in sky.text
    assert 'url.searchParams.set("radius", String(radius))' in sky.text
    assert "window.parent.postMessage" in sky.text
    assert "Plotly.newPlot" in sky.text
    assert "sdb-review-relatives" in sky.text
    assert 'id="toggle-review-drawer"' in sky.text
    assert "Show review tools" in sky.text
    assert "sdb-review-drawer-ready" in sky.text
    assert "sdb-review-drawer-toggle" in sky.text
    assert "sdb-review-drawer-state" in sky.text

    plotly = client.get("/assets/plotly.min.js")
    assert plotly.status_code == 200
    assert "max-age=31536000" in plotly.headers["cache-control"]
    assert "plotly.js v" in plotly.text

    payload = {
        "detection_id": measurements[0].detection_id,
        "scope_target": system.sdbid,
        "contributors": [component_a.sdbid, component_b.sdbid],
        "include_composite_scope": True,
        "measurement_ids": [row.id for row in measurements],
        "target_role": "",
        "target_state": "",
    }
    preview = client.post("/api/decision/preview", json=payload)
    assert preview.status_code == 200
    preview_value = preview.json()
    assert preview_value["has_changes"] is True
    assert preview_value["suggested_reason"].startswith("Reviewed allwise source")
    assert len(preview_value["add_assignments"]) == 4
    assert preview_value["human_summary"]["title"] == "Decision changes ready"
    assert any("Add contributor" in row for row in preview_value["human_summary"]["changes"])

    applied = client.post("/api/decision/apply", json={
        **payload,
        "actor": "browser reviewer",
        "reason": "WISE covers both components",
        "state_token": preview_value["state_token"],
    })
    assert applied.status_code == 200
    assert applied.json()["applied"]["assignments_added"] == 4
    with session_factory() as session:
        associations = list(session.scalars(select(MeasurementTargetAssociation)))
    assert len(associations) == 6

    eligibility_preview = client.post("/api/eligibility/preview", json={
        "changes": [{
            "measurement_id": next(
                row.id for row in measurements if row.band == "WISE22"
            ),
            "excluded": True,
        }],
    })
    assert eligibility_preview.status_code == 200
    eligibility_value = eligibility_preview.json()
    assert eligibility_value["human_summary"]["title"] == (
        "Fit include/exclude changes ready"
    )
    eligibility_apply = client.post("/api/eligibility/apply", json={
        "changes": [{
            "measurement_id": next(
                row.id for row in measurements if row.band == "WISE22"
            ),
            "excluded": True,
        }],
        "actor": "browser reviewer",
        "reason": "poor catalog quality",
        "state_token": eligibility_value["state_token"],
    })
    assert eligibility_apply.status_code == 200
    assert eligibility_apply.json()["applied"]["actions_added"] == 1
    with session_factory() as session:
        action = session.scalar(select(MeasurementEligibilityAction))
    assert (action.measurement_id, action.excluded) == (
        next(row.id for row in measurements if row.band == "WISE22"),
        True,
    )

    lifecycle_preview = client.post("/api/lifecycle/preview", json={
        "target": system.sdbid,
        "role": "physical",
        "state": "active",
    })
    assert lifecycle_preview.status_code == 200
    lifecycle_value = lifecycle_preview.json()
    assert lifecycle_value["interpretation"]["model_target"] is True
    assert lifecycle_value["human_summary"]["title"] == "Role changes ready"
    lifecycle_apply = client.post("/api/lifecycle/apply", json={
        "target": system.sdbid,
        "role": "physical",
        "state": "active",
        "actor": "browser reviewer",
        "reason": "use one combined-light model",
        "state_token": lifecycle_value["state_token"],
    })
    assert lifecycle_apply.status_code == 200
    assert lifecycle_apply.json()["applied"]["lifecycle_actions"] == 1


def test_review_external_routes_redirect_to_configured_mirrors(
    session_factory, monkeypatch,
):
    monkeypatch.setenv("SDB_SIMBAD_SERVER", "simbad.idia.ac.za")
    monkeypatch.setenv("SDB_VIZIER_SERVER", "vizier.idia.ac.za")
    client = TestClient(
        create_review_app(session_factory, all_targets=True),
        follow_redirects=False,
    )

    simbad = client.get("/external/simbad/id?name=HD%201326")
    assert simbad.status_code == 302
    assert simbad.headers["location"] == (
        "https://simbad.idia.ac.za/simbad/sim-id?"
        "submit=submit+id&Ident=HD+1326"
    )

    catalog = client.get(
        "/external/vizier/catalog?source=II%2F328%2Fallwise"
    )
    assert catalog.status_code == 302
    assert catalog.headers["location"] == (
        "https://vizier.idia.ac.za/viz-bin/VizieR?"
        "-source=II%2F328%2Fallwise"
    )

    row = client.get(
        "/external/vizier/row?source=II%2F328%2Fallwise"
        "&column=AllWISE&value=J025959.07%2B000020.3"
    )
    assert row.status_code == 302
    assert row.headers["location"] == (
        "https://vizier.idia.ac.za/viz-bin/VizieR-5?"
        "-out.add=.&-source=II%2F328%2Fallwise"
        "&AllWISE===J025959.07%2B000020.3"
    )


def test_review_ui_applies_catalog_target_association_without_provider_query(
    session_factory, monkeypatch,
):
    monkeypatch.setenv("SDB_ACTOR", "browser reviewer")
    identity = IdentityService(session_factory)
    parent = identity.add(AddRequest(ra_deg=10.0, dec_deg=0.0))
    component = identity.add(
        AddRequest(ra_deg=10.0 + 4.2 / 3600.0, dec_deg=0.0)
    )
    CatalogAcquisitionService(session_factory, {
        "2mass": FakeCatalog([
            candidate("parent", ra=10.0, dec=0.0),
            candidate(
                "component",
                ra=10.0 + 4.1 / 3600.0,
                dec=0.0,
            ),
        ]),
    }).refresh(parent.sdbid, "2mass")
    with session_factory() as session:
        detection, raw = session.execute(
            select(CatalogDetection, RawCatalogRow)
            .join(
                RawCatalogRow,
                RawCatalogRow.detection_id == CatalogDetection.id,
            )
            .where(CatalogDetection.source_id == "component")
        ).one()

    client = TestClient(create_review_app(session_factory))
    payload = {
        "target": component.sdbid,
        "detection_id": detection.id,
        "raw_row_id": raw.id,
        "action": "accept",
    }
    preview = client.post(
        "/api/catalog-association/preview", json=payload,
    )
    assert preview.status_code == 200
    value = preview.json()
    assert value["has_changes"] is True
    assert value["human_summary"]["title"] == (
        "Catalog source association ready"
    )
    applied = client.post(
        "/api/catalog-association/apply",
        json={
            **payload,
            "state_token": value["state_token"],
            "actor": "browser reviewer",
            "reason": value["suggested_reason"],
        },
    )
    assert applied.status_code == 200
    with session_factory() as session:
        action = session.scalar(select(CatalogTargetAssociationAction))
        assert action is not None
        assert action.target_id == component.target_id
        assert action.detection_id == detection.id
        assert action.action == "accept"


def test_review_ui_places_source_association_before_photometry_controls(
    session_factory, monkeypatch,
):
    monkeypatch.setenv("SDB_ACTOR", "browser reviewer")
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10.0, dec_deg=0.0)
    )
    CatalogAcquisitionService(session_factory, {
        "2mass": FakeCatalog([
            candidate("source", ra=10.0, dec=0.0),
        ]),
    }).refresh(target.sdbid, "2mass")

    workspace = TestClient(
        create_review_app(session_factory)
    ).get(f"/target/{target.sdbid}")

    assert workspace.status_code == 200
    assert workspace.text.index(
        'id="catalog-association-editor"'
    ) < workspace.text.index('id="detection-editors"')


def test_review_ui_assignment_drawer_uses_snapshot_catalog_display_id(
    session_factory,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    CatalogAcquisitionService(session_factory, {
        "hip2": FakeCatalog(
            [CatalogCandidate(
                source_id="36948",
                ra_deg=10,
                dec_deg=-20,
                epoch=1991.25,
                payload={"HIP": 36948},
                measurements=(MeasurementValue(
                    band="HP",
                    value=8.36,
                    resolution_major_arcsec=0.1,
                    resolution_minor_arcsec=0.1,
                    resolution_kind="test",
                    resolution_reference="test",
                ),),
            )],
            name="hip2",
            release="fake-hip2",
            query_epoch=1991.25,
        ),
    }).refresh(target.sdbid, "hip2")

    client = TestClient(create_review_app(session_factory))
    workspace = client.get(f"/target/{target.sdbid}")
    sky = client.get(f"/target/{target.sdbid}/sky")

    assert workspace.status_code == 200
    assert "<h3>hip2 · HIP 36948</h3>" in workspace.text
    assert "pointDisplayId(point)" in workspace.text
    assert sky.status_code == 200
    assert '"source_display_name": "HIP 36948"' in sky.text


def test_review_ui_previews_and_imports_immediate_simbad_relatives(session_factory):
    root = _root_with_metadata(session_factory)
    identity = IdentityService(
        session_factory,
        simbad=FakeSimbad({
            "HD 1B": simbad_result(
                "HD 1B",
                astrometry(10.001, -20.0, source="simbad"),
                ("WDS J00400-2000B",),
            ),
        }),
    )
    update_calls = []

    class FakeRelativeUpdateService:
        def update_targets(self, targets, *, providers, force):
            references = tuple(targets)
            update_calls.append((references, tuple(providers), force))
            return UpdateSummary(
                target_count=len(references),
                refreshed=0,
                skipped=0,
                missing=0,
                failed=0,
                items=(),
            )

    client = TestClient(create_review_app(
        session_factory,
        identity_service_factory=lambda: identity,
        catalog_coverage_providers=("gaia_dr3", "2mass"),
        catalog_update_factory=FakeRelativeUpdateService,
    ))

    preview = client.post("/api/relatives/preview", json={"target": root.sdbid})
    assert preview.status_code == 200
    value = preview.json()
    assert value["has_changes"] is True
    assert value["counts"] == {
        "import": 1,
        "reconcile": 0,
        "complete": 0,
        "context_only": 2,
        "review_required": 1,
    }
    assert value["human_summary"]["title"] == "SIMBAD-relative changes ready"
    assert any("Import HD 1B" in row for row in value["human_summary"]["changes"])
    assert any(
        "HD 1 b — planet" in row
        for row in value["human_summary"]["warnings"]
    )
    selected_id = next(
        row["relationship_id"]
        for row in value["relatives"]
        if row["main_id"] == "HD 1B"
    )

    applied = client.post("/api/relatives/apply", json={
        "target": root.sdbid,
        "actor": "browser reviewer",
        "reason": "import immediate stellar relatives",
        "state_token": value["state_token"],
        "selected_relationship_ids": [selected_id],
    })
    assert applied.status_code == 200
    result = applied.json()
    assert result["imported"] == 1
    assert result["failed"] == 0
    assert result["human_summary"]["title"].startswith("Relative import finished")
    assert any("Imported HD 1B" in row for row in result["human_summary"]["changes"])
    imported_sdbid = next(
        row["matched_sdbid"] for row in result["relatives"]
        if row["action"] == "imported"
    )
    assert update_calls == [(
        (imported_sdbid,),
        ("simbad", "gaia_dr3", "2mass"),
        False,
    )]
    assert result["update_summary"]["target_count"] == 1
    assert any(
        "Configured provider coverage" in fact
        for fact in result["human_summary"]["facts"]
    )

    current = client.post(
        "/api/relatives/preview", json={"target": root.sdbid},
    ).json()
    assert current["has_changes"] is False
    assert current["counts"]["complete"] == 1
    assert current["counts"]["import"] == 0
    assert current["counts"]["reconcile"] == 0

    _wise_measurements(session_factory, root)
    workspace = client.get(f"/target/{root.sdbid}")
    assert workspace.status_code == 200
    assert "<code>HD 1 AB</code>" in workspace.text
    assert "<code>HD 1B</code> (physical)" in workspace.text


def test_review_ui_searches_and_imports_selected_nearby_simbad_objects(
    session_factory,
):
    simbad = FakeSimbad(
        resolutions={
            "HD 1": simbad_result(
                "HD   1",
                astrometry(10.0, -20.0, source="simbad"),
            ),
            "HD   1B": simbad_result(
                "HD   1B",
                astrometry(10.001, -20.0, source="simbad"),
            ),
        },
        neighbours=[
            SimbadNeighbour(
                1,
                "HD   1",
                astrometry(10.0, -20.0, source="simbad"),
                0.0,
                primary_object_type="Star",
                object_type_label="Star",
            ),
            SimbadNeighbour(
                2,
                "HD   1B",
                astrometry(10.001, -20.0, source="simbad"),
                3.38,
                primary_object_type="Star",
                object_type_label="Star",
                spectral_type="M3V",
            ),
            SimbadNeighbour(
                3,
                "HD   1b",
                astrometry(10.0, -20.0, source="simbad"),
                0.0,
                primary_object_type="Planet",
                object_type_label="Planet",
                object_types=("Planet",),
            ),
        ],
    )
    identity = IdentityService(session_factory, simbad=simbad)
    root = identity.add(AddRequest(name="HD 1"))
    update_calls = []

    class FakeUpdateService:
        def update_targets(self, targets, *, providers, force):
            update_calls.append((tuple(targets), tuple(providers), force))
            return UpdateSummary(
                target_count=len(tuple(targets)),
                refreshed=0,
                skipped=0,
                missing=0,
                failed=0,
                items=(),
            )

    client = TestClient(create_review_app(
        session_factory,
        identity_service_factory=lambda: identity,
        catalog_coverage_providers=("gaia_dr3", "2mass"),
        catalog_update_factory=FakeUpdateService,
    ))

    workspace = client.get(f"/target/{root.sdbid}")
    assert workspace.status_code == 200
    assert '<button id="nearby-import" type="button"' in workspace.text
    assert "Import nearby SIMBAD objects" in workspace.text

    searched = client.post("/api/nearby-import/search", json={
        "target": root.sdbid,
        "radius_arcsec": 60,
    })
    assert searched.status_code == 200
    search = searched.json()
    assert search["new_count"] == 1
    assert search["blocked_count"] == 1
    assert search["candidates"][0]["current_target"] is True
    assert search["candidates"][0]["selectable"] is False
    assert search["candidates"][1]["main_id"] == "HD   1b"
    assert search["candidates"][1]["blocked_reason"] == "planet"
    assert search["candidates"][1]["selectable"] is False
    assert search["candidates"][2]["main_id"] == "HD   1B"
    assert search["candidates"][2]["selectable"] is True

    applied = client.post("/api/nearby-import/apply", json={
        "target": root.sdbid,
        "main_ids": ["HD   1B"],
    })
    assert applied.status_code == 200
    value = applied.json()
    assert value["created_count"] == 1
    assert value["failed_count"] == 0
    assert value["items"][0]["requested_name"] == "HD   1B"
    assert value["human_summary"]["title"].startswith(
        "Nearby import finished"
    )
    assert update_calls == [(
        (value["items"][0]["sdbid"],),
        ("simbad", "gaia_dr3", "2mass"),
        False,
    )]


def test_review_ui_previews_catalog_accept_no_match_and_retry(session_factory):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    adapter = AllWiseAdapter()
    rows = [
        {
            "AllWISE": "one", "RAJ2000": 10.00010, "DEJ2000": -20,
            "qph": "AAAA", "ccf": "0000", "W1mag": 7.0, "e_W1mag": 0.1,
        },
        {
            "AllWISE": "two", "RAJ2000": 10.00011, "DEJ2000": -20,
            "qph": "AAAA", "ccf": "0000", "W1mag": 8.0, "e_W1mag": 0.1,
        },
    ]
    adapter.query = lambda context: [
        adapter.parse_row(row) for row in rows
    ]
    service = CatalogAcquisitionService(session_factory, {"allwise": adapter})
    decisions = CatalogDecisionService(
        session_factory, {"allwise": adapter}, acquisition=service,
    )
    ambiguous = service.refresh(target.sdbid, "allwise")
    with session_factory() as session:
        candidate = session.scalar(
            select(RawCatalogRow)
            .where(RawCatalogRow.run_id == ambiguous.run_id)
            .order_by(RawCatalogRow.id.desc())
        )

    client = TestClient(create_review_app(
        session_factory,
        catalog_service_factory=lambda provider, action: decisions,
    ))
    workspace = client.get(f"/target/{target.sdbid}")
    assert "Preview accept candidate" in workspace.text
    assert "Preview no match" in workspace.text
    assert "/api/provider-result/preview" in workspace.text

    accepted = client.post("/api/provider-result/preview", json={
        "action": "accept_candidate",
        "run_id": ambiguous.run_id,
        "raw_row_id": candidate.id,
    })
    assert accepted.status_code == 200
    assert accepted.json()["human_summary"]["title"] == (
        "Catalog candidate ready to accept"
    )

    no_match = client.post("/api/provider-result/preview", json={
        "action": "reviewed_no_match",
        "run_id": ambiguous.run_id,
        "raw_row_id": candidate.id,
    })
    assert no_match.status_code == 200
    no_match_value = no_match.json()
    applied = client.post("/api/provider-result/apply", json={
        "action": "reviewed_no_match",
        "run_id": ambiguous.run_id,
        "raw_row_id": candidate.id,
        "actor": "browser reviewer",
        "reason": "neither candidate is the target",
        "state_token": no_match_value["state_token"],
    })
    assert applied.status_code == 200
    assert applied.json()["applied"]["status"] == "no_match"

    stale = client.post("/api/provider-result/apply", json={
        "action": "accept_candidate",
        "run_id": ambiguous.run_id,
        "raw_row_id": candidate.id,
        "actor": "browser reviewer",
        "reason": "stale choice",
        "state_token": accepted.json()["state_token"],
    })
    assert stale.status_code == 409
    assert "changed after preview" in stale.json()["detail"]

    repeated_preview = client.post("/api/provider-result/preview", json={
        "action": "reviewed_no_match",
        "run_id": ambiguous.run_id,
        "raw_row_id": candidate.id,
    })
    assert repeated_preview.status_code == 200
    assert repeated_preview.json()["has_changes"] is False
    with session_factory() as session:
        action = session.scalar(
            select(CatalogResultDecision)
            .where(CatalogResultDecision.action == "reviewed_no_match")
        )
        assert action.reason == "neither candidate is the target"
        assert session.query(CatalogResultDecision).count() == 1

    def fail(_context):
        raise ProviderError("temporary provider failure", transient=True)

    adapter.query = fail
    failed = service.refresh(target.sdbid, "allwise")
    sky = client.get(f"/target/{target.sdbid}/sky")
    assert "provider failure" in sky.text
    assert "transient_failure" in sky.text
    retry = client.post("/api/provider-result/preview", json={
        "action": "retry",
        "run_id": failed.run_id,
        "raw_row_id": None,
    })
    assert retry.status_code == 200
    assert retry.json()["human_summary"]["title"] == "Provider retry ready"


def test_review_ui_relative_import_is_disabled_without_live_identity_service(session_factory):
    root = _root_with_metadata(session_factory)
    client = TestClient(create_review_app(session_factory))
    preview = client.post("/api/relatives/preview", json={"target": root.sdbid})

    applied = client.post("/api/relatives/apply", json={
        "target": root.sdbid,
        "actor": "browser reviewer",
        "reason": "should fail offline",
        "state_token": preview.json()["state_token"],
        "selected_relationship_ids": [
            row["relationship_id"]
            for row in preview.json()["relatives"]
            if row["recommended_selected"]
        ],
    })

    assert applied.status_code == 409
    assert "offline review mode" in applied.json()["detail"]


def test_review_ui_collapses_ordinary_attribution_as_an_exception(
    session_factory,
):
    target = IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    _wise_measurements(session_factory, target, source_id="ordinary-wise")

    workspace = TestClient(create_review_app(session_factory)).get(
        f"/target/{target.sdbid}"
    )

    assert workspace.status_code == 200
    assert "Photometry follows the accepted source association" in workspace.text
    assert "No separate assignment decision is needed" in workspace.text
    assert "Change attribution (exception)" in workspace.text


def test_review_ui_filters_and_navigates_the_unresolved_queue(session_factory):
    identity = IdentityService(session_factory)
    first = identity.add(AddRequest(ra_deg=10, dec_deg=-20))
    second = identity.add(AddRequest(ra_deg=10.0002, dec_deg=-20))
    samples = SampleService(session_factory)
    samples.create("navigation")
    for index, target in enumerate((first, second)):
        measurement = _wise_measurements(
            session_factory,
            target,
            source_id=f"navigation-wise-{index}",
            ra=10 + index * 0.0002,
        )[0]
        assign_measurement_target(
            session_factory,
            measurement.id,
            target.sdbid,
            role="composite_scope",
            method="fixture",
            actor="test",
            reason="unresolved queue fixture",
        )
        samples.add(
            "navigation", target.sdbid, actor="test", reason="queue fixture",
        )

    ordered = sorted([first.sdbid, second.sdbid])
    client = TestClient(create_review_app(session_factory, sample="navigation"))
    _wait_for_queue(client)
    queue = client.get("/")
    assert queue.status_code == 200
    assert "Showing <strong>1–2</strong> of 2 matching targets (2 total)" in queue.text
    assert "Page <strong>1</strong> of 1" in queue.text
    assert 'name="page_size"' in queue.text
    assert 'name="priority"' in queue.text
    assert 'name="classification"' in queue.text
    assert 'name="provider"' in queue.text
    assert f"position=0" in queue.text

    filtered = client.get("/", params={"search": second.sdbid})
    assert filtered.status_code == 200
    assert "Showing <strong>1–1</strong> of 1 matching targets (2 total)" in filtered.text
    assert second.sdbid in filtered.text
    assert first.sdbid not in filtered.text

    target = client.get(
        f"/target/{ordered[0]}", params={"position": 0},
    )
    assert target.status_code == 200
    assert "1 of 2" in target.text
    assert "rel='next'" in target.text
    assert quote(ordered[1]) in target.text
    assert "Measurement applies to the combined system" not in target.text

    filtered_out = client.get(
        f"/target/{ordered[0]}",
        params={"search": ordered[1], "position": 0},
    )
    assert filtered_out.status_code == 200
    assert "resolved/filtered out · 1 remain" in filtered_out.text
    assert quote(ordered[1]) in filtered_out.text


def test_review_ui_catalog_coverage_previews_and_updates_only_system_gaps(
    session_factory,
):
    system, component_a, component_b = _configured_system(session_factory)
    calls = []

    class FakeUpdateService:
        def update_targets(self, target_references, *, providers, force):
            calls.append((tuple(target_references), tuple(providers), force))
            return UpdateSummary(
                target_count=len(tuple(target_references)),
                refreshed=1,
                skipped=0,
                missing=0,
                failed=0,
                items=(
                    UpdateItem(
                        system.target_id,
                        system.sdbid,
                        "2mass",
                        "refreshed",
                        "no_match",
                    ),
                ),
            )

    client = TestClient(create_review_app(
        session_factory,
        catalog_coverage_providers=("2mass", "tycho2"),
        catalog_update_factory=FakeUpdateService,
    ))
    workspace = client.get(f"/target/{component_b.sdbid}")
    assert workspace.status_code == 200
    assert "Catalog coverage 0/6" in workspace.text

    preview_response = client.post(
        "/api/catalog-coverage/preview",
        json={"target": component_b.sdbid},
    )
    assert preview_response.status_code == 200
    preview = preview_response.json()
    assert preview["missing_count"] == 6
    assert preview["update_available"] is True
    assert {
        row["target_sdbid"] for row in preview["coverage"]
    } == {system.sdbid, component_a.sdbid, component_b.sdbid}

    applied = client.post(
        "/api/catalog-coverage/apply",
        json={
            "target": component_b.sdbid,
            "state_token": preview["state_token"],
        },
    )
    assert applied.status_code == 200
    assert applied.json()["applied"]["refreshed"] == 1
    assert calls == [(
        (system.sdbid, component_a.sdbid, component_b.sdbid),
        ("2mass", "tycho2"),
        False,
    )]


def test_review_ui_catalog_coverage_normalizes_stored_candidates_offline(
    session_factory,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    adapter = AllWiseAdapter()
    query_count = 0

    def query(context):
        nonlocal query_count
        query_count += 1
        return [
            adapter.parse_row({
                "AllWISE": f"J004000.0{index}-200000.0",
                "RAJ2000": 10.00010 + index * 0.00001,
                "DEJ2000": -20.0,
                "W1mag": 7.0 + index,
                "e_W1mag": 0.02,
                "qph": "AAAA",
                "ccf": "0000",
            })
            for index in range(2)
        ]

    adapter.query = query
    service = CatalogAcquisitionService(session_factory, {"allwise": adapter})
    assert service.refresh(target.sdbid, "allwise").status == "ambiguous"
    with session_factory.begin() as session:
        session.execute(delete(NormalizedMeasurement))
        for detection in session.scalars(select(CatalogDetection)):
            detection.normalization_status = "pending"
            detection.normalized_at = None

    client = TestClient(create_review_app(
        session_factory,
        catalog_coverage_providers=("allwise",),
        catalog_service_factory=lambda provider, action: CatalogNormalizationService(
            session_factory, {"allwise": adapter},
        ),
    ))
    preview = client.post(
        "/api/catalog-coverage/preview",
        json={"target": target.sdbid},
    ).json()

    assert preview["missing_count"] == 0
    assert preview["normalization_count"] == 2
    assert preview["update_available"] is False
    assert preview["action_available"] is True

    applied = client.post(
        "/api/catalog-coverage/apply",
        json={"target": target.sdbid, "state_token": preview["state_token"]},
    )

    assert applied.status_code == 200
    assert applied.json()["normalization_applied"][0]["completed"] == 2
    assert query_count == 1
    with session_factory() as session:
        assert session.query(NormalizedMeasurement).count() == 2


def test_review_ui_refuses_non_local_bind(session_factory):
    try:
        serve_review_ui(
            session_factory,
            sample=None,
            host="0.0.0.0",
            port=8765,
        )
    except ValueError as error:
        assert "localhost only" in str(error)
    else:  # pragma: no cover - explicit failure is more informative than pytest helper
        raise AssertionError("non-local review bind was accepted")


def test_review_serve_accepts_actor_preset():
    args = parser().parse_args([
        "review", "serve", "--sample", "rehearsal", "--actor", "Grant",
        "--base-path", "/review", "--sdf-base-url", "",
        "--auth-user-header", "X-SDF-User",
        "--auth-session-secret-file", "/srv/sdb/session-secret",
    ])

    assert args.actor == "Grant"
    assert args.base_path == "/review"
    assert args.sdf_base_url == ""
    assert args.auth_user_header == "X-SDF-User"


def test_review_proxy_mount_authenticates_admin_and_owns_actor(
    session_factory, tmp_path,
):
    target = IdentityService(session_factory).add(
        AddRequest(ra_deg=10.0, dec_deg=-20.0)
    )
    users = UserService(session_factory)
    users.add("grant", admin=True)
    users.add("alice")
    export_calls = []

    class FakeExportService:
        def export(self, output_dir, *, target_reference):
            export_calls.append((output_dir, target_reference))
            return PackageExportSummary(
                run_id=1,
                selection_kind="target",
                selection_value=target_reference,
                selected_target_count=1,
                target_count=1,
                package_count=1,
                exported=1,
                skipped=0,
                failed=0,
                manifest="export-1-manifest.json",
            )

    client = TestClient(create_review_app(
        session_factory,
        all_targets=True,
        base_path="/review",
        sdf_base_url="",
        auth_user_header="X-SDF-User",
        auth_session_secret=b"a-shared-session-secret-with-32-bytes",
        csrf_token="test-token",
        export_service=FakeExportService(),
        export_root=tmp_path / "export",
    ))

    login = client.get("/", follow_redirects=False)
    assert login.status_code == 303
    assert login.headers["location"].startswith("/auth/login?next=")
    assert "%2Freview%2F" in login.headers["location"]
    assert client.get("/", headers={"X-SDF-User": "alice"}).status_code == 403

    headers = {"X-SDF-User": "grant"}
    _wait_for_queue(client, headers=headers)
    queue = client.get("/", params={"view": "all"}, headers=headers)
    assert queue.status_code == 200
    assert f"/review/target/{target.sdbid}" in queue.text
    assert 'href="/">Home</a>' in queue.text
    assert 'href="/docs">Docs</a>' in queue.text
    assert f"href='/target/{target.sdbid}'>SED</a>" in queue.text
    catalogs = client.get("/catalogs", headers=headers)
    assert catalogs.status_code == 200
    assert 'href="/">Home</a>' in catalogs.text
    assert 'href="/docs">Docs</a>' in catalogs.text
    page = client.get(f"/target/{target.sdbid}", headers=headers)
    assert page.status_code == 200
    assert '<base href="/review/">' in page.text
    assert f'src="/review/target/{target.sdbid}/sky"' in page.text
    assert f'href="/target/{target.sdbid}"' in page.text
    assert ">SED</a>" in page.text
    assert f'href="/admin/target/{target.sdbid}"' in page.text
    assert 'id="actor" value="grant" readonly' in page.text
    assert 'id="export-target" type="button" title=' in page.text

    export = client.post("/api/export", json={
        "target": target.sdbid,
    }, headers={**headers, "X-SDB-Token": "test-token"})
    assert export.status_code == 202
    export_job = export.json()
    assert export_job["actor"] == "grant"
    for _ in range(100):
        export_job = client.get(
            f"/api/export/{export_job['id']}", headers=headers,
        ).json()
        if export_job["status"] not in {"queued", "running"}:
            break
        sleep(0.01)
    assert export_job["status"] == "completed"
    assert export_job["summary"]["exported"] == 1
    assert export_job["sed_url"] == f"/target/{target.sdbid}"
    assert export_job["fit_status_url"].startswith(
        f"/admin/target/{target.sdbid}/api/status?since="
    )
    assert export_calls == [(tmp_path / "export", target.sdbid)]

    payload = {
        "target": target.sdbid,
        "role": "physical",
        "state": "active",
        "actor": "forged",
    }
    assert client.post(
        "/api/lifecycle/preview", json=payload, headers=headers,
    ).status_code == 403
    write_headers = {**headers, "X-SDB-Token": "test-token"}
    preview = client.post(
        "/api/lifecycle/preview", json=payload, headers=write_headers,
    )
    assert preview.status_code == 200
    applied = client.post("/api/lifecycle/apply", json={
        **payload,
        "reason": "Authenticated review",
        "state_token": preview.json()["state_token"],
    }, headers=write_headers)
    assert applied.status_code == 200
    with session_factory() as session:
        action = session.scalar(select(TargetLifecycleAction))
    assert action.actor == "grant"


def test_review_serve_all_selects_all_targets(
    session_factory, db_path, monkeypatch,
):
    identity = IdentityService(session_factory)
    first = identity.add(AddRequest(ra_deg=10.0, dec_deg=-20.0))
    second = identity.add(AddRequest(ra_deg=20.0, dec_deg=-30.0))
    args = parser().parse_args(["review", "serve", "--all"])

    served = {}

    def fake_serve_review_ui(_sessions, **kwargs):
        served.update(kwargs)

    monkeypatch.setattr(
        "sdb_identity.review.app.serve_review_ui",
        fake_serve_review_ui,
    )
    exit_code = main([
        "--database", str(db_path), "--offline", "review", "serve", "--all",
    ])

    client = TestClient(create_review_app(session_factory, all_targets=True))
    _wait_for_queue(client)
    report = client.get("/api/readiness")
    page = client.get("/", params={"view": "all"})

    assert args.review_all is True
    assert args.sample is None
    assert exit_code == 0
    assert served["sample"] is None
    assert served["all_targets"] is True
    assert served["service_health_config"] is None
    assert report.status_code == 200
    assert report.json()["selection"]["all"] is True
    assert {row["sdbid"] for row in report.json()["rows"]} == {
        first.sdbid,
        second.sdbid,
    }
    assert page.status_code == 200
    assert "Data review: all targets" in page.text
    assert first.sdbid in page.text
    assert second.sdbid in page.text


def test_review_queue_loading_does_not_block_opening_a_target(session_factory, monkeypatch):
    target = IdentityService(session_factory).add(AddRequest(ra_deg=10, dec_deg=-20))
    started, release = Event(), Event()
    project = ReviewDashboardCache._project

    def delayed_project(cache, selection):
        started.set()
        assert release.wait(5)
        return project(cache, selection)

    monkeypatch.setattr(ReviewDashboardCache, "_project", delayed_project)
    client = TestClient(create_review_app(
        session_factory, all_targets=True, base_path="/review",
    ))
    try:
        loading = client.get("/", params={"view": "all"})
        assert loading.status_code == 200
        assert "Preparing the review queue." in loading.text
        assert 'data-endpoint="/review/api/readiness/status"' in loading.text
        assert started.wait(5)
        assert client.get("/api/readiness").status_code == 202
        assert client.get(f"/target/{target.sdbid}").status_code == 200
        workspace = client.get(f"/api/target/{target.sdbid}").json()
        assert workspace["navigation"] is None
        assert not release.is_set()
    finally:
        release.set()
    _wait_for_queue(client)
    assert target.sdbid in client.get("/", params={"view": "all"}).text


def test_review_queue_filters_all_targets_by_current_sample_membership(session_factory):
    identity = IdentityService(session_factory)
    member = identity.add(AddRequest(ra_deg=10, dec_deg=-20))
    other = identity.add(AddRequest(ra_deg=20, dec_deg=-20))
    samples = SampleService(session_factory)
    samples.create("CDDS_test")
    samples.add("CDDS_test", member.sdbid, actor="test")
    samples.add("CDDS_test", other.sdbid, actor="test")
    client = TestClient(create_review_app(session_factory, all_targets=True))
    _wait_for_queue(client)
    params = {"sample": "CDDS_test", "view": "coverage"}
    initial = client.get("/", params=params)
    assert initial.status_code == 200
    assert "<option value='CDDS_test' selected>CDDS_test</option>" in initial.text
    assert member.sdbid in initial.text and other.sdbid in initial.text
    assert "2 matching targets (2 total)" in initial.text
    assert 'href=' in initial.text and "sample=CDDS_test" in initial.text
    page = client.get(f"/api/target/{member.sdbid}", params=params).json()
    assert page["navigation"]["count"] == 2
    assert "sample=CDDS_test" in page["navigation"]["back_url"]
    samples.remove("CDDS_test", other.sdbid, actor="test")
    filtered = client.get("/", params=params)
    assert "1 matching targets (1 total)" in filtered.text
    assert member.sdbid in filtered.text and other.sdbid not in filtered.text
