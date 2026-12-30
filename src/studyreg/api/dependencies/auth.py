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
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.api.dependencies.admin import _extract_bearer_token, get_request_settings
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.models import (
    AuthSession,
    GlobalRole,
    MembershipStatus,
    ProgramMembershipRole,
    StudyProgram,
    User,
    UserProgramMembership,
)
from studyreg.security import (
    AnonymousPrincipal,
    AuthenticationError,
    AuthenticationUnavailableError,
    AuthorizationError,
    AuthorizationPolicy,
    HumanPrincipal,
    IdentityProvider,
    ProgramMembershipGrant,
    WorkerIdentityProvider,
    WorkerServicePrincipal,
    create_human_identity_provider,
    create_worker_identity_provider,
)
from studyreg.security.passwords import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    hash_session_token,
    verify_csrf_token,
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


_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _resolve_cookie_session_human(
    request: Request,
    session: Session,
    *,
    require_csrf: bool = True,
) -> tuple[HumanPrincipal, AuthSession] | None:
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_cookie or not raw_cookie.strip():
        return None
    token_hash = hash_session_token(raw_cookie.strip())
    auth_session = session.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash))
    now = datetime.now(UTC)
    if (
        auth_session is None
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise _unauthorized("Session expired or invalid. Please sign in again.")

    user = session.get(User, auth_session.user_id)
    if user is None or not user.is_active:
        raise _unauthorized("Account is inactive or unavailable.")

    if require_csrf and request.method.upper() in _STATE_CHANGING_METHODS:
        supplied_csrf = request.headers.get(CSRF_HEADER_NAME)
        if not verify_csrf_token(supplied_csrf, auth_session.csrf_token):
            raise _forbidden("CSRF verification failed. Please reload and try again.")

    rows = session.execute(
        select(UserProgramMembership, StudyProgram.institution_id)
        .join(StudyProgram, StudyProgram.id == UserProgramMembership.study_program_id)
        .where(
            UserProgramMembership.user_id == user.id,
            UserProgramMembership.status == MembershipStatus.ACTIVE.value,
        )
    ).all()
    grants = tuple(
        ProgramMembershipGrant(
            study_program_id=membership.study_program_id,
            institution_id=institution_id,
            role=ProgramMembershipRole(membership.role),
            status=MembershipStatus(membership.status),
            granted_at=membership.granted_at,
            expires_at=membership.expires_at,
        )
        for membership, institution_id in rows
        if membership.expires_at is None or membership.expires_at > now
    )
    principal = HumanPrincipal(
        user_id=user.id,
        issuer=user.issuer,
        external_subject=user.external_subject,
        global_role=GlobalRole(user.global_role) if user.global_role is not None else None,
        is_active=user.is_active,
        memberships=grants,
        token_expires_at=auth_session.expires_at,
    )
    return principal, auth_session


def get_current_human_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_oidc_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_request_settings)],
    session: Annotated[Session, Depends(get_db_session)],
    resolver: Annotated[IdentityResolutionService, Depends(get_identity_resolution_service)],
) -> HumanPrincipal:
    """Authenticate via Authorization Bearer JWT (priority) or HttpOnly session cookie + CSRF."""
    raw_header = request.headers.get("authorization")
    if raw_header is not None:
        token = _extract_bearer_token(raw_header)
        if token is None:
            logger.warning("Rejected unauthenticated request: missing or malformed Bearer header.")
            raise _unauthorized()
        provider = get_human_identity_provider(request, settings)
        return _resolve_verified_human(
            token=token,
            provider=provider,
            session=session,
            resolver=resolver,
        )

    cookie_result = _resolve_cookie_session_human(request, session)
    if cookie_result is not None:
        return cookie_result[0]

    logger.warning("Rejected unauthenticated request: missing Bearer header and session cookie.")
    raise _unauthorized()


def get_optional_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_oidc_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_request_settings)],
    session: Annotated[Session, Depends(get_db_session)],
    resolver: Annotated[IdentityResolutionService, Depends(get_identity_resolution_service)],
) -> HumanPrincipal | AnonymousPrincipal:
    """Return authenticated HumanPrincipal (Bearer or cookie) or AnonymousPrincipal if enabled."""
    raw_header = request.headers.get("authorization")
    if raw_header is not None:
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

    cookie_result = _resolve_cookie_session_human(request, session)
    if cookie_result is not None:
        return cookie_result[0]

    if settings.AUTH_ALLOW_ANONYMOUS_PUBLIC:
        return AnonymousPrincipal()
    raise _unauthorized()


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
