from __future__ import annotations

import os
import secrets
import threading
import webbrowser
from pathlib import Path
from typing import Callable
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from ..config import SdbConfig
from ..service import IdentityService
from .auth import ReviewAuthorizer, normalize_base_path


def create_review_app(
    session_factory: sessionmaker[Session], *, sample: str | None = None,
    all_targets: bool = False,
    default_actor: str | None = None,
    identity_service_factory: Callable[[], IdentityService] | None = None,
    catalog_service_factory: Callable[[str, str], object] | None = None,
    catalog_coverage_providers: tuple[str, ...] | None = None,
    catalog_update_factory: Callable[[], object] | None = None,
    reference_store: object | None = None,
    asset_root: str | Path | None = None,
    base_path: str = "",
    sdf_base_url: str | None = None,
    auth_user_header: str | None = None,
    auth_session_secret: bytes | str | None = None,
    auth_login_url: str = "/auth/login",
    csrf_token: str | None = None,
    export_service: object | None = None,
    export_root: str | Path | None = None,
    service_health_config: SdbConfig | None = None,
):
    try:
        from fastapi import FastAPI
    except ImportError as error:  # pragma: no cover - depends on optional install
        raise RuntimeError(
            "review UI dependencies are missing; install with pip install -e '.[review]'"
        ) from error

    from .routes.decisions import register_decision_routes
    from .routes.imports import register_import_routes
    from .routes.pages import register_page_routes
    from .routes.service_health import register_service_health_routes
    from .context import ReviewWebContext
    from .dashboard_cache import ReviewDashboardCache
    from .sky_cache import ReviewSkyCache
    from .export_jobs import ReviewExportQueue
    from .service_health import ReviewServiceHealth

    if bool(auth_user_header) != bool(auth_session_secret):
        raise ValueError(
            "review authentication requires both user header and session secret"
        )
    authorizer = (
        ReviewAuthorizer(
            session_factory=session_factory,
            user_header=str(auth_user_header),
            session_secret=auth_session_secret,
        )
        if auth_user_header and auth_session_secret else None
    )
    app = FastAPI(title="sdb review", docs_url=None, redoc_url=None)
    export_root_path = (
        None if export_root is None
        else Path(export_root).expanduser().resolve()
    )
    export_queue = (
        ReviewExportQueue(export_service, export_root_path)
        if export_service is not None and export_root_path is not None else None
    )
    context = ReviewWebContext(
        session_factory=session_factory,
        sample=sample,
        all_targets=all_targets,
        default_actor=(
            str(default_actor or "").strip()
            or os.environ.get("SDB_ACTOR", "").strip()
        ),
        review_session_id=uuid4().hex,
        identity_service_factory=identity_service_factory,
        catalog_service_factory=catalog_service_factory,
        catalog_coverage_providers=catalog_coverage_providers,
        catalog_update_factory=catalog_update_factory,
        reference_store=reference_store,
        asset_root=(
            None if asset_root is None
            else Path(asset_root).expanduser().resolve()
        ),
        dashboard_cache=ReviewDashboardCache(
            session_factory,
            sample=sample,
            all_targets=all_targets,
            catalog_providers=catalog_coverage_providers,
        ) if sample is not None or all_targets else None,
        sky_cache=ReviewSkyCache(
            session_factory,
            asset_root=(
                None if asset_root is None
                else Path(asset_root).expanduser().resolve()
            ),
        ),
        base_path=normalize_base_path(base_path),
        sdf_base_url=(
            str(sdf_base_url).rstrip("/") if sdf_base_url is not None else None
        ),
        authorizer=authorizer,
        csrf_token=csrf_token or secrets.token_urlsafe(24),
        export_service=export_service,
        export_root=export_root_path,
        export_queue=export_queue,
        service_health=(
            None if service_health_config is None
            else ReviewServiceHealth(service_health_config)
        ),
    )
    if export_queue is not None:
        app.router.add_event_handler("shutdown", export_queue.close)
    if context.dashboard_cache is not None:
        app.router.add_event_handler("shutdown", context.dashboard_cache.close)

    if authorizer is not None:
        from fastapi.responses import JSONResponse, RedirectResponse

        @app.middleware("http")
        async def authenticate_review_request(request, call_next):
            try:
                authorizer.principal(request.headers)
            except PermissionError as error:
                if (
                    request.method == "GET"
                    and "authentication" in str(error)
                ):
                    destination = context.base_path + request.url.path
                    if request.url.query:
                        destination += "?" + request.url.query
                    return RedirectResponse(
                        str(auth_login_url).rstrip("?")
                        + "?next=" + quote(destination, safe=""),
                        status_code=303,
                    )
                return JSONResponse(
                    {"detail": str(error)},
                    status_code=(
                        401 if "authentication" in str(error) else 403
                    ),
                )
            if (
                request.method == "POST"
                and request.headers.get("X-SDB-Token") != context.csrf_token
            ):
                return JSONResponse(
                    {"detail": "invalid review request token"}, status_code=403
                )
            return await call_next(request)
    register_page_routes(app, context)
    register_service_health_routes(app, context)
    register_decision_routes(app, context)
    register_import_routes(app, context)
    return app


def serve_review_ui(
    session_factory: sessionmaker[Session],
    *,
    sample: str | None,
    all_targets: bool = False,
    default_actor: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
    identity_service_factory: Callable[[], IdentityService] | None = None,
    catalog_service_factory: Callable[[str, str], object] | None = None,
    catalog_coverage_providers: tuple[str, ...] | None = None,
    catalog_update_factory: Callable[[], object] | None = None,
    reference_store: object | None = None,
    asset_root: str | Path | None = None,
    base_path: str = "",
    sdf_base_url: str | None = None,
    auth_user_header: str | None = None,
    auth_session_secret: bytes | str | None = None,
    auth_login_url: str = "/auth/login",
    export_service: object | None = None,
    export_root: str | Path | None = None,
    service_health_config: SdbConfig | None = None,
) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("the review UI currently binds to localhost only")
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    try:
        import uvicorn
    except ImportError as error:  # pragma: no cover - depends on optional install
        raise RuntimeError(
            "review UI dependencies are missing; install with pip install -e '.[review]'"
        ) from error
    app = create_review_app(
        session_factory,
        sample=sample,
        all_targets=all_targets,
        default_actor=default_actor,
        identity_service_factory=identity_service_factory,
        catalog_service_factory=catalog_service_factory,
        catalog_coverage_providers=catalog_coverage_providers,
        catalog_update_factory=catalog_update_factory,
        reference_store=reference_store,
        asset_root=asset_root,
        base_path=base_path,
        sdf_base_url=sdf_base_url,
        auth_user_header=auth_user_header,
        auth_session_secret=auth_session_secret,
        auth_login_url=auth_login_url,
        export_service=export_service,
        export_root=export_root,
        service_health_config=service_health_config,
    )
    url = f"http://{host}:{port}{normalize_base_path(base_path)}/"
    if open_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="info")
