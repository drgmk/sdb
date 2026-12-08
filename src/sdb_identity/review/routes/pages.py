"""Read-only page and projection routes for the review server."""

from __future__ import annotations

from fastapi import Request

from ...catalogs.overview import catalog_overview
from ...external_services import (
    simbad_identifier_url,
    vizier_catalog_url,
    vizier_row_url,
)
from ...samples.service import SampleService
from ..dashboard import review_dashboard_summary
from ..pages import (
    render_catalogs_page,
    render_page,
    render_queue_loading_page,
    render_queue_page,
    render_target_page,
)
from ..context import ReviewWebContext
from ...spectra import SpectralService
from ..workspace import DEFAULT_QUEUE_VIEW, build_target_workspace, queue_filters


def register_page_routes(app: object, context: ReviewWebContext) -> None:
    from fastapi import HTTPException
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

    @app.get("/assets/plotly.min.js")
    def plotly_javascript():
        from plotly.offline import get_plotlyjs

        return Response(
            content=get_plotlyjs(),
            media_type="application/javascript",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
            },
        )

    @app.get("/external/simbad/id")
    def external_simbad_identifier(name: str):
        if not name.strip():
            raise HTTPException(status_code=400, detail="SIMBAD name is required")
        return RedirectResponse(
            simbad_identifier_url(name.strip()), status_code=302,
        )

    @app.get("/external/vizier/catalog")
    def external_vizier_catalog(source: str):
        if not source.strip():
            raise HTTPException(status_code=400, detail="VizieR source is required")
        return RedirectResponse(
            vizier_catalog_url(source.strip()), status_code=302,
        )

    @app.get("/external/vizier/row")
    def external_vizier_row(source: str, column: str, value: str):
        if not source.strip() or not column.strip() or not value.strip():
            raise HTTPException(
                status_code=400,
                detail="VizieR source, column, and value are required",
            )
        return RedirectResponse(
            vizier_row_url(
                source.strip(), column.strip(), value.strip(),
            ),
            status_code=302,
        )

    @app.get("/", response_class=HTMLResponse)
    def index(
        view: str = DEFAULT_QUEUE_VIEW,
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
        sample: str = "",
        page: int = 1,
        page_size: int = 100,
    ):
        if context.dashboard_cache is None:
            return render_page(
                "sdb review",
                "<main><h1><code>sdb</code> review</h1><p>Start the server with "
                "<code>--sample NAME</code> or <code>--all</code> to populate "
                "the readiness queue."
                "</p></main>",
                base_path=context.base_path,
            )
        snapshot = context.dashboard_cache.request_refresh()
        filters = queue_filters(
            view=view, priority=priority, role=role, classification=classification,
            provider=provider, search=search, sample=sample if context.all_targets else "",
        )
        samples = SampleService(context.session_factory)
        sample_names = samples.names() if context.all_targets else None
        if (
            sample_names is not None and filters.get("sample")
            and filters["sample"] not in sample_names
        ):
            raise HTTPException(status_code=404, detail="sample not found")
        label = context.sample or filters.get("sample") or "all targets"
        page_size = page_size if page_size in {50, 100, 250} else 100
        if snapshot.report is None:
            return render_queue_loading_page(
                label, snapshot, filters, page=page, page_size=page_size,
                base_path=context.base_path,
            )
        try:
            report = _sample_report(samples, snapshot.report, filters.get("sample"))
        except KeyError as error:
            raise HTTPException(status_code=404, detail="sample not found") from error
        return render_queue_page(
            label, report, filters, page=page, page_size=page_size,
            base_path=context.base_path,
            sdf_base_url=context.sdf_base_url,
            sample_names=sample_names, snapshot=snapshot,
        )

    @app.get("/target/{sdbid}", response_class=HTMLResponse)
    def target(
        request: Request,
        sdbid: str,
        view: str = DEFAULT_QUEUE_VIEW,
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
        sample: str = "",
        position: int | None = None,
    ):
        try:
            workspace = _workspace(
                context,
                sdbid,
                view=view,
                priority=priority,
                role=role,
                classification=classification,
                provider=provider,
                search=search,
                sample=sample,
                position=position,
            )
            return render_target_page(
                workspace,
                default_actor=context.actor_for_request(request),
                review_session_id=context.review_session_id,
                base_path=context.base_path,
                sdf_base_url=context.sdf_base_url,
                actor_locked=context.proxy_auth_enabled,
                csrf_token=(
                    context.csrf_token if context.proxy_auth_enabled else ""
                ),
                export_available=(
                    context.export_queue is not None
                ),
            )
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/target/{sdbid}/sky", response_class=HTMLResponse)
    def target_sky(sdbid: str, radius: float | None = None):
        try:
            return context.sky_cache.render(
                sdbid,
                radius_arcsec=radius,
                base_path=context.base_path,
            )
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/readiness")
    def readiness_api():
        snapshot = queue_snapshot()
        status_code = (
            200 if snapshot.report is not None
            else 503 if snapshot.state == "error" else 202
        )
        return JSONResponse(
            {**(snapshot.report or {}), "queue": snapshot.status()},
            status_code=status_code, headers={"Cache-Control": "no-store"},
        )

    def queue_snapshot():
        if context.dashboard_cache is None:
            raise HTTPException(status_code=400, detail="server has no target selection")
        return context.dashboard_cache.request_refresh()

    @app.get("/api/readiness/status")
    def readiness_status():
        return JSONResponse(
            queue_snapshot().status(), headers={"Cache-Control": "no-store"},
        )

    @app.get("/catalogs", response_class=HTMLResponse)
    def catalogs_page():
        return render_catalogs_page(
            catalog_overview(
                context.reference_store,
                context.session_factory,
                enabled_providers=context.catalog_coverage_providers,
            ),
            base_path=context.base_path,
            sdf_base_url=context.sdf_base_url,
            service_health_available=context.service_health is not None,
            csrf_token=context.csrf_token,
        )

    @app.get("/api/catalogs")
    def catalogs_api():
        return catalog_overview(
            context.reference_store,
            context.session_factory,
            enabled_providers=context.catalog_coverage_providers,
        )

    @app.get("/api/target/{sdbid}")
    def target_api(
        sdbid: str,
        view: str = DEFAULT_QUEUE_VIEW,
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
        sample: str = "",
        position: int | None = None,
    ):
        try:
            return _workspace(
                context,
                sdbid,
                view=view,
                priority=priority,
                role=role,
                classification=classification,
                provider=provider,
                search=search,
                sample=sample,
                position=position,
            ).as_dict()
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/target/{sdbid}/spectra")
    def target_spectra_api(sdbid: str):
        try:
            from ...spectra import spitzer_discovery_status

            return {
                "target": sdbid,
                "products": SpectralService(
                    context.session_factory, ".",
                ).status(sdbid),
                "spitzer_discovery": spitzer_discovery_status(
                    context.session_factory, sdbid,
                ),
            }
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error


def _workspace(
    context: ReviewWebContext,
    sdbid: str,
    *,
    view: str,
    priority: str,
    role: str,
    classification: str,
    provider: str,
    search: str,
    sample: str,
    position: int | None,
):
    filters = queue_filters(
        view=view, priority=priority, role=role, classification=classification,
        provider=provider, search=search, sample=sample if context.all_targets else "",
    )
    report = (
        None if context.dashboard_cache is None
        else context.dashboard_cache.snapshot().report
    )
    if report is not None and "sample" in filters:
        try:
            report = _sample_report(
                SampleService(context.session_factory), report, filters["sample"],
            )
        except KeyError:
            # A deleted sample is not a reason to block access to the target.
            filters.pop("sample")
            report = None
    return build_target_workspace(
        context.session_factory,
        sdbid,
        filters=filters,
        position=position,
        catalog_coverage_providers=context.catalog_coverage_providers,
        catalog_update_available=context.catalog_update_factory is not None,
        nearby_import_available=(
            context.identity_service_factory is not None
            and context.catalog_update_factory is not None
        ),
        queue_report=report,
    )


def _sample_report(
    samples: SampleService, report: dict[str, object], sample: str | None,
) -> dict[str, object]:
    if not sample:
        return report
    members = samples.member_ids(sample)
    rows = [row for row in report["rows"] if row["target_id"] in members]
    return {**report, "rows": rows, "summary": review_dashboard_summary(rows)}
