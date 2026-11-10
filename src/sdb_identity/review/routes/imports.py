"""Import and catalog-coverage routes for the review server."""

from __future__ import annotations

from dataclasses import asdict
from urllib.parse import quote, urlencode

from fastapi import Request

from ...spectra import discover_spitzer_observations
from ..import_commands import (
    apply_nearby_import_command,
    review_catalog_coverage_command,
    review_relatives_command,
    search_nearby_import_command,
)
from ..context import ReviewWebContext


def register_import_routes(app: object, context: ReviewWebContext) -> None:
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse

    def command_error(error: Exception) -> HTTPException:
        return HTTPException(status_code=409, detail=str(error))

    def export_job_payload(job: object) -> dict[str, object]:
        value = job.as_dict()
        if job.status == "completed" and context.sdf_base_url is not None:
            base = context.sdf_base_url.rstrip("/")
            identifier = quote(job.target, safe="")
            value["sed_url"] = base + "/target/" + identifier
            value["fit_status_url"] = (
                base + "/admin/target/" + identifier + "/api/status?" +
                urlencode({"since": job.started_at or job.created_at})
            )
        return value

    @app.post("/api/export")
    async def export_target(request: Request, payload: dict[str, object]):
        payload = context.prepare_payload(payload, request)
        try:
            target = str(payload.get("target") or "").strip()
            if not target:
                raise ValueError("target is required")
            if context.export_queue is None:
                raise RuntimeError("package export is not configured")
            job = context.export_queue.submit(
                target, actor=str(payload.get("actor") or ""),
            )
            return JSONResponse(export_job_payload(job), status_code=202)
        except (KeyError, OSError, TypeError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.get("/api/export/{job_id}")
    async def export_status(job_id: str):
        try:
            if context.export_queue is None:
                raise RuntimeError("package export is not configured")
            return export_job_payload(context.export_queue.get(job_id))
        except (KeyError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/relatives/preview")
    async def relatives_preview(request: Request, payload: dict[str, object]):
        payload = context.prepare_payload(payload, request)
        try:
            return review_relatives_command(
                context.session_factory,
                context.identity_service_factory,
                context.catalog_update_factory,
                context.catalog_coverage_providers,
                payload,
                apply=False,
            )
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/relatives/apply")
    async def relatives_apply(request: Request, payload: dict[str, object]):
        payload = context.prepare_payload(payload, request)
        try:
            value = review_relatives_command(
                context.session_factory,
                context.identity_service_factory,
                context.catalog_update_factory,
                context.catalog_coverage_providers,
                payload,
                apply=True,
            )
            if context.dashboard_cache is not None:
                context.dashboard_cache.invalidate()
            if context.sky_cache is not None:
                context.sky_cache.invalidate()
            return value
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/catalog-coverage/preview")
    async def catalog_coverage_preview(
        request: Request, payload: dict[str, object],
    ):
        payload = context.prepare_payload(payload, request)
        try:
            return review_catalog_coverage_command(
                context.session_factory,
                context.catalog_coverage_providers,
                context.catalog_update_factory,
                context.catalog_service_factory,
                payload,
                apply=False,
            )
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/catalog-coverage/apply")
    async def catalog_coverage_apply(
        request: Request, payload: dict[str, object],
    ):
        payload = context.prepare_payload(payload, request)
        try:
            value = review_catalog_coverage_command(
                context.session_factory,
                context.catalog_coverage_providers,
                context.catalog_update_factory,
                context.catalog_service_factory,
                payload,
                apply=True,
            )
            if context.dashboard_cache is not None:
                context.dashboard_cache.refresh_related(
                    target_references=(str(payload["target"]),),
                )
            if context.sky_cache is not None:
                context.sky_cache.invalidate_related(
                    (str(payload["target"]),),
                )
            return value
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/nearby-import/search")
    async def nearby_import_search(
        request: Request, payload: dict[str, object],
    ):
        payload = context.prepare_payload(payload, request)
        try:
            return search_nearby_import_command(
                context.session_factory,
                context.identity_service_factory,
                payload,
            )
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/nearby-import/apply")
    async def nearby_import_apply(
        request: Request, payload: dict[str, object],
    ):
        payload = context.prepare_payload(payload, request)
        try:
            value = apply_nearby_import_command(
                context.session_factory,
                context.identity_service_factory,
                context.catalog_update_factory,
                context.catalog_coverage_providers,
                payload,
            )
            if context.dashboard_cache is not None:
                context.dashboard_cache.invalidate()
            if context.sky_cache is not None:
                context.sky_cache.invalidate()
            return value
        except (KeyError, ValueError, RuntimeError) as error:
            raise command_error(error) from error

    @app.post("/api/spectra/discover-spitzer")
    async def spectra_discover_spitzer(
        request: Request, payload: dict[str, object],
    ):
        payload = context.prepare_payload(payload, request)
        try:
            target = str(payload.get("target") or "").strip()
            if not target:
                raise ValueError("target is required")
            radius = float(payload.get("radius_arcsec") or 6.0)
            return asdict(discover_spitzer_observations(
                context.session_factory,
                target,
                radius_arcsec=radius,
            ))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            raise command_error(error) from error
