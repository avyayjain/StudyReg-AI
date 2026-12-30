"""FastAPI application factory, lifespan management, and safe error handlers."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from studyreg.api.routes import (
    admin_router,
    auth_router,
    catalog_router,
    citations_router,
    documents_router,
    health_router,
    me_router,
    programs_router,
    qa_router,
)
from studyreg.config import Settings, get_settings
from studyreg.db import (
    create_db_engine,
    create_session_factory,
    dispose_engine,
    get_engine,
)
from studyreg.metrics import metrics
from studyreg.security.logging import install_pii_safe_logging

logger = logging.getLogger("studyreg.api")

_SAFE_HTTP_ERROR_MESSAGES: dict[int, str] = {
    status.HTTP_404_NOT_FOUND: "Not Found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "Method Not Allowed",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application without import-time DB connections."""
    cfg = settings if settings is not None else get_settings()
    using_default_settings = settings is None
    install_pii_safe_logging(logging.getLogger("studyreg"))
    install_pii_safe_logging(logger)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = cfg
        engine = get_engine() if using_default_settings else create_db_engine(cfg)
        app.state.db_engine = engine
        app.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            engine.dispose()
            if using_default_settings:
                dispose_engine()

    docs_enabled = cfg.APP_ENV != "production"
    app = FastAPI(
        title=cfg.APP_NAME,
        version="0.1.0",
        debug=False,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    _SAFE_HTTP_ERROR_MESSAGES[status.HTTP_429_TOO_MANY_REQUESTS] = (
        "Rate limit exceeded. Please retry shortly."
    )

    @app.middleware("http")
    async def _security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'"
        )
        if cfg.APP_ENV == "production" and request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        if response.status_code >= 400:
            metrics.increment("http_errors")
        metrics.increment("http_requests")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        _request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        safe_detail = _SAFE_HTTP_ERROR_MESSAGES.get(exc.status_code, "Request failed.")
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": safe_detail},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        _request: Request,
        _exc: RequestValidationError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Request validation failed."},
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        # Log exception type only; never expose stack traces, SQL, or credentials.
        logger.error("Unhandled application error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(me_router)
    app.include_router(programs_router)
    app.include_router(catalog_router)
    app.include_router(citations_router)
    app.include_router(qa_router)
    app.include_router(admin_router)
    app.include_router(documents_router)
    return app
