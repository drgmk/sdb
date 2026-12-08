"""Read the cached probe results or start a new diagnostic run."""

from dataclasses import asdict

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from ..context import ReviewWebContext


def register_service_health_routes(app: object, context: ReviewWebContext) -> None:
    def monitor():
        if context.service_health is None:
            raise HTTPException(status_code=404, detail="remote service checks are disabled")
        return context.service_health

    @app.get("/api/catalogs/service-health")
    def service_health_status():
        return JSONResponse(
            asdict(monitor().snapshot()), headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/catalogs/service-health")
    def start_service_health_check(request: Request):
        service = monitor()
        # Also require the page token for unauthenticated, localhost-only review.
        if request.headers.get("X-SDB-Token") != context.csrf_token:
            raise HTTPException(status_code=403, detail="invalid review request token")
        snapshot = service.start()
        return JSONResponse(
            asdict(snapshot), status_code=202 if snapshot.running else 503,
            headers={"Cache-Control": "no-store"},
        )
