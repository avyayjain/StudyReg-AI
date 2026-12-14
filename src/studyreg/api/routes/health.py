"""Health-check endpoints for application liveness and database readiness."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from studyreg.config import Settings, get_settings
from studyreg.db import DatabaseHealthStatus, check_database_health
from studyreg.schemas.health import LivenessResponse, ReadinessResponse

router = APIRouter(prefix="/health", tags=["health"])


@router.get(
    "/live",
    response_model=LivenessResponse,
    status_code=status.HTTP_200_OK,
    summary="Application liveness check",
)
def liveness_check(request: Request) -> LivenessResponse:
    """Confirm the FastAPI process is responsive without touching PostgreSQL."""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    return LivenessResponse(
        status="ok",
        app_name=settings.APP_NAME,
        environment=settings.APP_ENV,
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        status.HTTP_200_OK: {"model": ReadinessResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse},
    },
    summary="Database and pgvector readiness check",
)
def readiness_check(request: Request) -> JSONResponse:
    """Delegate readiness checks to `check_database_health()` and return public JSON."""
    engine = getattr(request.app.state, "db_engine", None)
    settings = getattr(request.app.state, "settings", None)

    report = check_database_health(engine=engine, settings=settings)
    http_status = (
        status.HTTP_200_OK
        if report.status is DatabaseHealthStatus.HEALTHY
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(status_code=http_status, content=report.to_public_dict())
