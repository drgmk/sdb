"""Dependencies shared by the local review HTTP route groups."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from ..service import IdentityService
from .auth import ReviewAuthorizer
from .dashboard_cache import ReviewDashboardCache
from .service_health import ReviewServiceHealth
from .sky_cache import ReviewSkyCache


@dataclass(frozen=True)
class ReviewWebContext:
    session_factory: sessionmaker[Session]
    sample: str | None = None
    all_targets: bool = False
    default_actor: str = ""
    review_session_id: str = ""
    identity_service_factory: Callable[[], IdentityService] | None = None
    catalog_service_factory: Callable[[str, str], object] | None = None
    catalog_coverage_providers: tuple[str, ...] | None = None
    catalog_update_factory: Callable[[], object] | None = None
    reference_store: object | None = None
    asset_root: Path | None = None
    dashboard_cache: ReviewDashboardCache | None = None
    sky_cache: ReviewSkyCache | None = None
    base_path: str = ""
    sdf_base_url: str | None = None
    authorizer: ReviewAuthorizer | None = None
    csrf_token: str = ""
    export_service: object | None = None
    export_root: Path | None = None
    export_queue: object | None = None
    service_health: ReviewServiceHealth | None = None

    @property
    def proxy_auth_enabled(self) -> bool:
        return self.authorizer is not None

    def actor_for_request(self, request: object) -> str:
        if self.authorizer is None:
            return self.default_actor
        return self.authorizer.principal(request.headers).username

    def prepare_payload(
        self, payload: dict[str, object], request: object,
    ) -> dict[str, object]:
        value = dict(payload)
        if self.authorizer is not None:
            value["actor"] = self.actor_for_request(request)
        return value
