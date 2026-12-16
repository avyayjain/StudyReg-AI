"""Reusable FastAPI authentication and program-authorization dependencies.

These dependencies establish the Phase 1D-C identity and RBAC foundation. Existing
bootstrap `ADMIN_API_TOKEN` enforcement (`require_admin`) remains isolated and unchanged
until Phase 1D-D protected API cutover.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from studyreg.api.dependencies.admin import _extract_bearer_token, get_request_settings
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.security import (
    AnonymousPrincipal,
    AuthenticationError,
    AuthenticationUnavailableError,
    AuthorizationError,
    AuthorizationPolicy,
    HumanPrincipal,
    IdentityProvider,
    WorkerIdentityProvider,
    WorkerServicePrincipal,
    create_human_identity_provider,
    create_worker_identity_provider,
)
from studyreg.services import IdentityResolutionService

logger = logging.getLogger("studyreg.api.dependencies.auth")

_auth_init_lock = threading.Lock()
_oidc_bearer_scheme = HTTPBearer(
    auto_error=False,
    description="OIDC or development-signed Bearer JWT.",
)


def _unauthorized(detail: str = "Missing or invalid authentication credentials.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(detail: str = "Forbidden.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=detail,
    )


def _unavailable(detail: str = "Authentication service is unavailable.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
    )


def get_human_identity_provider(
    request: Request,
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> IdentityProvider:
    """Lazily instantiate and cache app-scoped human IdentityProvider on app.state."""
    cached = getattr(request.app.state, "human_identity_provider", None)
    if cached is not None:
        return cached

    with _auth_init_lock:
        cached = getattr(request.app.state, "human_identity_provider", None)
        if cached is None:
            try:
                provider = create_human_identity_provider(settings)
            except AuthenticationUnavailableError as exc:
                logger.error(
                    "Human identity provider initialization failed (error_code=%s).",
                    exc.error_code,
                )
                raise _unavailable() from None
            request.app.state.human_identity_provider = provider
            cached = provider
    return cached


def get_worker_identity_provider(
    request: Request,
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> WorkerIdentityProvider:
    """Lazily instantiate and cache app-scoped WorkerIdentityProvider on app.state."""
    cached = getattr(request.app.state, "worker_identity_provider", None)
    if cached is not None:
        return cached

    with _auth_init_lock:
        cached = getattr(request.app.state, "worker_identity_provider", None)
        if cached is None:
            try:
                provider = create_worker_identity_provider(settings)
            except AuthenticationUnavailableError as exc:
                logger.error(
                    "Worker identity provider initialization failed (error_code=%s).",
                    exc.error_code,
                )
                raise _unavailable() from None
            request.app.state.worker_identity_provider = provider
            cached = provider
    return cached


def get_authorization_policy() -> AuthorizationPolicy:
    """Return stateless AuthorizationPolicy evaluator."""
    return AuthorizationPolicy()


def get_identity_resolution_service() -> IdentityResolutionService:
    """Return IdentityResolutionService mapping verified claims to database Users."""
    return IdentityResolutionService()


def _resolve_verified_human(
    *,
    token: str,
    provider: IdentityProvider,
    session: Session,
    resolver: IdentityResolutionService,
) -> HumanPrincipal:
    try:
        verified = provider.verify_bearer_token(token)
    except AuthenticationUnavailableError as exc:
        logger.warning(
            "Human token verification unavailable (error_code=%s).",
            exc.error_code,
        )
        raise _unavailable() from None
    except AuthenticationError as exc:
        logger.warning("Human token verification rejected (error_code=%s).", exc.error_code)
        raise _unauthorized() from None

    try:
        principal, newly_provisioned = resolver.resolve_human_principal(session, verified)
    except AuthenticationError as exc:
        session.rollback()
        logger.warning("Human user resolution rejected (error_code=%s).", exc.error_code)
        raise _unauthorized() from None
    except Exception:
        session.rollback()
        logger.error("Database identity resolution failed unexpectedly.")
        raise _unavailable() from None

    if newly_provisioned:
        session.commit()
    return principal


def get_current_human_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_oidc_bearer_scheme)],
    provider: Annotated[IdentityProvider, Depends(get_human_identity_provider)],
    session: Annotated[Session, Depends(get_db_session)],
    resolver: Annotated[IdentityResolutionService, Depends(get_identity_resolution_service)],
) -> HumanPrincipal:
    """Require valid Bearer token strictly from Authorization header and resolve DB user."""
    raw_header = request.headers.get("authorization")
    token = _extract_bearer_token(raw_header)
    if token is None:
        logger.warning("Rejected unauthenticated request: missing or malformed Bearer header.")
        raise _unauthorized()

    return _resolve_verified_human(
        token=token,
        provider=provider,
        session=session,
        resolver=resolver,
    )


def get_optional_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_oidc_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_request_settings)],
    session: Annotated[Session, Depends(get_db_session)],
    resolver: Annotated[IdentityResolutionService, Depends(get_identity_resolution_service)],
) -> HumanPrincipal | AnonymousPrincipal:
    """Return authenticated HumanPrincipal or AnonymousPrincipal when explicitly enabled.

    If an `Authorization` header is supplied, invalid or expired credentials always return
    `401 Unauthorized` rather than silently downgrading to anonymous access.
    """
    raw_header = request.headers.get("authorization")
    if raw_header is None:
        if settings.AUTH_ALLOW_ANONYMOUS_PUBLIC:
            return AnonymousPrincipal()
        raise _unauthorized()

    token = _extract_bearer_token(raw_header)
    if token is None:
        raise _unauthorized()

    provider = get_human_identity_provider(request, settings)
    return _resolve_verified_human(
        token=token,
        provider=provider,
        session=session,
        resolver=resolver,
    )


def get_current_worker_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_oidc_bearer_scheme)],
    provider: Annotated[WorkerIdentityProvider, Depends(get_worker_identity_provider)],
) -> WorkerServicePrincipal:
    """Require valid worker machine Bearer OIDC token (never accepts human or dev tokens)."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        raise _unauthorized()

    try:
        return provider.verify_worker_token(token)
    except AuthenticationUnavailableError as exc:
        logger.warning("Worker auth unavailable (error_code=%s).", exc.error_code)
        raise _unavailable() from None
    except AuthenticationError as exc:
        logger.warning("Worker token rejected (error_code=%s).", exc.error_code)
        raise _unauthorized() from None


def require_platform_admin(
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
) -> HumanPrincipal:
    """Enforce Platform Administrator global role on protected admin routes."""
    try:
        return policy.require_platform_admin(principal)
    except AuthorizationError as exc:
        logger.warning("Platform admin check denied (error_code=%s).", exc.error_code)
        raise _forbidden() from None


def make_program_access_dependency(
    *,
    allow_public_only: bool = False,
) -> Callable[..., HumanPrincipal | AnonymousPrincipal]:
    """Build a reusable FastAPI dependency enforcing `program_id` access policy."""

    def _dependency(
        program_id: uuid.UUID,
        principal: Annotated[
            HumanPrincipal | AnonymousPrincipal,
            Depends(get_optional_principal),
        ],
        policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    ) -> HumanPrincipal | AnonymousPrincipal:
        try:
            policy.require_program_access(
                principal,
                study_program_id=program_id,
                allow_public_only=allow_public_only,
            )
        except AuthorizationError as exc:
            logger.warning("Program access denied (error_code=%s).", exc.error_code)
            raise _forbidden() from None
        return principal

    return _dependency


require_program_access = make_program_access_dependency(allow_public_only=False)


def require_program_coordinator(
    program_id: uuid.UUID,
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
) -> HumanPrincipal:
    """Enforce Platform Admin or assigned active Program Coordinator for `program_id`."""
    try:
        return policy.require_program_coordinator(principal, study_program_id=program_id)
    except AuthorizationError as exc:
        logger.warning("Coordinator access denied (error_code=%s).", exc.error_code)
        raise _forbidden() from None


def make_worker_scope_dependency(
    *required_scopes: str,
) -> Callable[..., WorkerServicePrincipal]:
    """Build a reusable FastAPI dependency enforcing narrow worker operational scopes."""

    def _dependency(
        principal: Annotated[WorkerServicePrincipal, Depends(get_current_worker_principal)],
        policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    ) -> WorkerServicePrincipal:
        try:
            return policy.require_worker_scope(principal, required_scopes=required_scopes)
        except AuthorizationError as exc:
            logger.warning("Worker scope denied (error_code=%s).", exc.error_code)
            raise _forbidden() from None

    return _dependency
