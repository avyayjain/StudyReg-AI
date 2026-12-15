"""FastAPI admin bearer-token authentication dependency (fail-closed)."""

from __future__ import annotations

import logging
import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from studyreg.config import Settings, get_settings

logger = logging.getLogger("studyreg.api.dependencies.admin")

_bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Admin bearer token configured via ADMIN_API_TOKEN.",
)


def get_request_settings(request: Request) -> Settings:
    """Resolve application-scoped Settings without re-reading `.env` unnecessarily."""
    app_settings = getattr(request.app.state, "settings", None)
    if isinstance(app_settings, Settings):
        return app_settings
    return get_settings()


def _extract_bearer_token(authorization_header: str | None) -> str | None:
    """Parse strictly `Bearer <token>` from Authorization header; return None if malformed."""
    if not isinstance(authorization_header, str):
        return None
    stripped = authorization_header.strip()
    if not stripped:
        return None

    parts = stripped.split(" ")
    if len(parts) != 2:
        return None

    scheme, token = parts
    if scheme.lower() != "bearer" or not token:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in token):
        return None
    return token


def verify_admin_bearer_token(authorization_header: str | None, settings: Settings) -> None:
    """Validate Authorization header against configured ADMIN_API_TOKEN (fail closed)."""
    configured_secret = settings.ADMIN_API_TOKEN
    expected_token = (
        configured_secret.get_secret_value().strip() if configured_secret is not None else ""
    )
    if not expected_token:
        logger.warning("Admin endpoint rejected request: ADMIN_API_TOKEN is not configured.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication is not configured.",
        )

    supplied_token = _extract_bearer_token(authorization_header)
    if supplied_token is None:
        logger.warning("Admin endpoint rejected request: missing or malformed bearer token.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    expected_bytes = expected_token.encode("utf-8")
    supplied_bytes = supplied_token.encode("utf-8")
    if not secrets.compare_digest(supplied_bytes, expected_bytes):
        logger.warning("Admin endpoint rejected request: invalid bearer token.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_admin(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> None:
    """FastAPI dependency enforcing fail-closed Bearer token auth for admin routes."""
    verify_admin_bearer_token(request.headers.get("authorization"), settings)
