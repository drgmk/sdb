"""Read-only page and projection routes for the review server."""

from __future__ import annotations

from fastapi import Request

from ...catalogs.overview import catalog_overview
from ...external_services import (
    simbad_identifier_url,
    vizier_catalog_url,
    vizier_row_url,
)
from ..dashboard import review_dashboard_report
from ..pages import (
    render_catalogs_page,
    render_page,
    render_queue_page,
    render_target_page,
)
from ..sky_render import render_review_sky_html
from ..context import ReviewWebContext
from ..sky_view import build_review_sky_view
from ...spectra import SpectralService
from ..workspace import build_target_workspace, queue_filters


def register_page_routes(app: object, context: ReviewWebContext) -> None:
    from fastapi import HTTPException
    from fastapi.responses import HTMLResponse, RedirectResponse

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
        view: str = "actionable",
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
        page: int = 1,
        page_size: int = 100,
    ):
        if context.sample is None and not context.all_targets:
            return render_page(
                "sdb review",
                "<main><h1><code>sdb</code> review</h1><p>Start the server with "
                "<code>--sample NAME</code> or <code>--all</code> to populate "
                "the readiness queue."
                "</p></main>",
                base_path=context.base_path,
            )
        report = (
            context.dashboard_cache.get(detect_external_changes=True)
            if context.dashboard_cache is not None
            else review_dashboard_report(
                context.session_factory,
                sample=context.sample,
                all_targets=context.all_targets,
                catalog_providers=context.catalog_coverage_providers,
            )
        )
        return render_queue_page(
            context.sample or "all targets",
            report,
            queue_filters(
                view=view,
                priority=priority,
                role=role,
                classification=classification,
                provider=provider,
                search=search,
            ),
            page=page,
            page_size=page_size if page_size in {50, 100, 250} else 100,
            base_path=context.base_path,
            sdf_base_url=context.sdf_base_url,
        )

    @app.get("/target/{sdbid}", response_class=HTMLResponse)
    def target(
        request: Request,
        sdbid: str,
        view: str = "actionable",
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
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
            view = build_review_sky_view(
                context.session_factory,
                sdbid,
                radius_arcsec=radius,
            )
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        spectral_preview = (
            {"traces": [], "errors": []}
            if context.asset_root is None
            else SpectralService(
                context.session_factory, context.asset_root,
            ).preview_traces(sdbid)
        )
        return render_review_sky_html(
            view, embedded=True, spectral_preview=spectral_preview,
            base_path=context.base_path,
        )

    @app.get("/api/readiness")
    def readiness_api():
        if context.sample is None and not context.all_targets:
            raise HTTPException(
                status_code=400,
                detail="server has no target selection",
            )
        return (
            context.dashboard_cache.get(detect_external_changes=True)
            if context.dashboard_cache is not None
            else review_dashboard_report(
                context.session_factory,
                sample=context.sample,
                all_targets=context.all_targets,
                catalog_providers=context.catalog_coverage_providers,
            )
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
        view: str = "actionable",
        priority: str = "",
        role: str = "",
        classification: str = "",
        provider: str = "",
        search: str = "",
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
    position: int | None,
):
    return build_target_workspace(
        context.session_factory,
        sdbid,
        sample=context.sample,
        all_targets=context.all_targets,
        filters=queue_filters(
            view=view,
            priority=priority,
            role=role,
            classification=classification,
            provider=provider,
            search=search,
        ),
        position=position,
        catalog_coverage_providers=context.catalog_coverage_providers,
        catalog_update_available=context.catalog_update_factory is not None,
        nearby_import_available=(
            context.identity_service_factory is not None
            and context.catalog_update_factory is not None
        ),
        queue_report=(
            None
            if context.dashboard_cache is None
            else context.dashboard_cache.get()
        ),
    )
