from __future__ import annotations

import os
import threading
import webbrowser
from pathlib import Path
from typing import Callable
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from ..service import IdentityService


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
    from .context import ReviewWebContext
    from .dashboard_cache import ReviewDashboardCache

    app = FastAPI(title="SDB review", docs_url=None, redoc_url=None)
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
    )
    register_page_routes(app, context)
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
    )
    url = f"http://{host}:{port}/"
    if open_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="info")
