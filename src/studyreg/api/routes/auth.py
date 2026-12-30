"""Local email/password registration, login, session, CSRF, and logout endpoints."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.api.dependencies import get_request_settings
from studyreg.api.dependencies.auth import _resolve_cookie_session_human
from studyreg.api.rate_limit import InMemoryRateLimiter, enforce_rate_limit
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.models import (
    AuthSession,
    LocalCredential,
    MembershipStatus,
    ProgramMembershipRole,
    StudyProgram,
    User,
    UserProgramMembership,
)
from studyreg.security.passwords import (
    CSRF_COOKIE_NAME,
    LOCAL_AUTH_ISSUER,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    normalize_email,
    validate_password_policy,
    verify_password,
)

logger = logging.getLogger("studyreg.api.routes.auth")
router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])

_LOGIN_RATE_LIMITER = InMemoryRateLimiter(max_requests=10, window_seconds=60.0)
_REGISTER_RATE_LIMITER = InMemoryRateLimiter(max_requests=10, window_seconds=60.0)
_DUMMY_HASH = hash_password("DummyTimingSafePassword1!")
_SESSION_HOURS = 24
_REMEMBER_DAYS = 14


class AuthConfigResponse(BaseModel):
    """Non-sensitive auth capabilities consumed by the login/register pages."""

    local_auth_enabled: bool = True
    oidc_enabled: bool
    email_verification_enabled: bool = False
    password_reset_enabled: bool = False


class PublicProgramOption(BaseModel):
    """Non-sensitive active program option for student registration selection."""

    id: uuid.UUID
    program_code: str
    title: str
    degree_type: str


class RegisterRequest(BaseModel):
    """Self-service student registration payload (never accepts role overrides)."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=2, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)
    program_id: uuid.UUID | None = None
    accept_terms: bool


class RegisterResponse(BaseModel):
    """Sanitized registration result without secrets or internal hashes."""

    status: str = "registered"
    email_verified: bool = False
    verification_status: str = "pending_no_smtp"
    message: str


class LoginRequest(BaseModel):
    """Local credential sign-in payload."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False


class SessionMembershipItem(BaseModel):
    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    role: str
    status: str
    expires_at: datetime | None


class SessionUserResponse(BaseModel):
    user_id: uuid.UUID
    global_role: str | None
    is_active: bool
    memberships: list[SessionMembershipItem]
    full_name: str | None = None
    email_verified: bool = False


class SessionResponse(BaseModel):
    user: SessionUserResponse
    csrf_token: str
    auth_method: str


def _client_key(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _set_auth_cookies(
    response: Response,
    *,
    raw_session_token: str,
    csrf_token: str,
    remember_me: bool,
    secure: bool,
) -> None:
    max_age = _REMEMBER_DAYS * 86400 if remember_me else None
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_session_token,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
        max_age=max_age,
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
        max_age=max_age,
    )


def _clear_auth_cookies(response: Response, *, secure: bool) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", samesite="lax", secure=secure)
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/", samesite="lax", secure=secure)


def _serialize_session_user(session: Session, principal, *, full_name: str | None, verified: bool):
    _ = session
    return SessionUserResponse(
        user_id=principal.user_id,
        global_role=principal.global_role.value if principal.global_role is not None else None,
        is_active=principal.is_active,
        full_name=full_name,
        email_verified=verified,
        memberships=[
            SessionMembershipItem(
                study_program_id=m.study_program_id,
                institution_id=m.institution_id,
                role=m.role.value,
                status=m.status.value,
                expires_at=m.expires_at,
            )
            for m in principal.memberships
        ],
    )


@router.get("/config", response_model=AuthConfigResponse)
def get_auth_config(
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> AuthConfigResponse:
    """Expose boolean auth capabilities only (no issuer URLs or secrets)."""
    oidc_enabled = bool(
        settings.AUTH_PROVIDER == "oidc" and settings.OIDC_ISSUER_URL and settings.OIDC_AUDIENCE
    )
    return AuthConfigResponse(
        local_auth_enabled=True,
        oidc_enabled=oidc_enabled,
        email_verification_enabled=False,
        password_reset_enabled=False,
    )


@router.get("/programs", response_model=list[PublicProgramOption])
def list_registration_programs(
    session: Annotated[Session, Depends(get_db_session)],
) -> list[PublicProgramOption]:
    """Return active study program labels for the registration selector."""
    programs = list(
        session.scalars(
            select(StudyProgram)
            .where(StudyProgram.is_active.is_(True))
            .order_by(StudyProgram.program_code.asc())
        ).all()
    )
    return [
        PublicProgramOption(
            id=p.id,
            program_code=p.program_code,
            title=p.title,
            degree_type=p.degree_type,
        )
        for p in programs
    ]


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register_local_user(
    payload: RegisterRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> RegisterResponse | JSONResponse:
    """Create a least-privilege student account with scrypt-hashed local credentials."""
    enforce_rate_limit(
        _REGISTER_RATE_LIMITER,
        request,
        user_id=_client_key(request),
        bucket="auth_register",
    )
    if not payload.accept_terms:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "You must accept the terms and privacy notice to register."},
        )
    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Please enter your full name."},
        )
    try:
        email = normalize_email(payload.email)
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
        )
    if payload.password != payload.confirm_password:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Passwords do not match."},
        )
    try:
        validate_password_policy(payload.password)
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
        )

    existing = session.scalar(select(LocalCredential).where(LocalCredential.email == email))
    if existing is not None:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "An account with this email address already exists."},
        )

    selected_program: StudyProgram | None = None
    if payload.program_id is not None:
        selected_program = session.get(StudyProgram, payload.program_id)
        if selected_program is None or not selected_program.is_active:
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                content={"detail": "Selected study program is unavailable."},
            )

    now = datetime.now(UTC)
    user = User(
        id=uuid.uuid4(),
        issuer=LOCAL_AUTH_ISSUER,
        external_subject=str(uuid.uuid4()),
        global_role=None,  # Registration MUST NEVER grant admin or staff roles.
        is_active=True,
    )
    session.add(user)
    session.flush()

    cred = LocalCredential(
        id=uuid.uuid4(),
        user_id=user.id,
        email=email,
        full_name=full_name,
        password_hash=hash_password(payload.password),
        email_verified_at=None,  # No SMTP service configured yet; do not fake verification.
        terms_accepted_at=now,
    )
    session.add(cred)

    if selected_program is not None:
        # Strictly least-privilege STUDENT role only (cannot view staff_only pilot corpora).
        session.add(
            UserProgramMembership(
                id=uuid.uuid4(),
                user_id=user.id,
                study_program_id=selected_program.id,
                role=ProgramMembershipRole.STUDENT.value,
                status=MembershipStatus.ACTIVE.value,
                granted_at=now,
                expires_at=None,
            )
        )

    session.commit()
    logger.info("Local student account registered (user_id=%s).", user.id)
    return RegisterResponse(
        message=(
            "Account created successfully. Email verification is not yet configured in this "
            "environment; you can sign in with your credentials now."
        )
    )


@router.post("/login", response_model=SessionResponse)
def login_local_user(
    payload: LoginRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_request_settings)],
    session: Annotated[Session, Depends(get_db_session)],
) -> SessionResponse | JSONResponse:
    """Authenticate local credentials and issue an HttpOnly revocable session cookie + CSRF."""
    normalized_key = f"{_client_key(request)}:{payload.email.strip().lower()[:64]}"
    enforce_rate_limit(
        _LOGIN_RATE_LIMITER,
        request,
        user_id=normalized_key,
        bucket="auth_login",
    )
    try:
        email = normalize_email(payload.email)
    except ValueError:
        verify_password(payload.password, _DUMMY_HASH)
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Invalid email or password."},
        )

    cred = session.scalar(select(LocalCredential).where(LocalCredential.email == email))
    if cred is None:
        verify_password(payload.password, _DUMMY_HASH)
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Invalid email or password."},
        )

    if not verify_password(payload.password, cred.password_hash):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Invalid email or password."},
        )

    user = session.get(User, cred.user_id)
    if user is None or not user.is_active:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Invalid email or password."},
        )

    now = datetime.now(UTC)
    ttl = timedelta(days=_REMEMBER_DAYS) if payload.remember_me else timedelta(hours=_SESSION_HOURS)
    raw_token = generate_session_token()
    csrf_token = generate_csrf_token()
    auth_session = AuthSession(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_session_token(raw_token),
        csrf_token=csrf_token,
        remember_me=payload.remember_me,
        expires_at=now + ttl,
        created_at=now,
        last_seen_at=now,
    )
    session.add(auth_session)
    session.commit()

    secure_cookie = settings.APP_ENV == "production"
    _set_auth_cookies(
        response,
        raw_session_token=raw_token,
        csrf_token=csrf_token,
        remember_me=payload.remember_me,
        secure=secure_cookie,
    )

    # Resolve full principal & memberships via the shared helper
    rows = session.execute(
        select(UserProgramMembership, StudyProgram.institution_id)
        .join(StudyProgram, StudyProgram.id == UserProgramMembership.study_program_id)
        .where(
            UserProgramMembership.user_id == user.id,
            UserProgramMembership.status == MembershipStatus.ACTIVE.value,
        )
    ).all()
    items = [
        SessionMembershipItem(
            study_program_id=m.study_program_id,
            institution_id=inst_id,
            role=m.role,
            status=m.status,
            expires_at=m.expires_at,
        )
        for m, inst_id in rows
        if m.expires_at is None or m.expires_at > now
    ]
    return SessionResponse(
        user=SessionUserResponse(
            user_id=user.id,
            global_role=user.global_role,
            is_active=user.is_active,
            full_name=cred.full_name,
            email_verified=cred.email_verified_at is not None,
            memberships=items,
        ),
        csrf_token=csrf_token,
        auth_method="cookie",
    )


@router.get("/session", response_model=SessionResponse)
def get_current_session(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> SessionResponse | JSONResponse:
    """Return active cookie-authenticated user and CSRF token (used on browser refresh)."""
    cookie_result = _resolve_cookie_session_human(request, session, require_csrf=False)
    if cookie_result is None:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Not authenticated."},
        )
    principal, auth_session = cookie_result
    cred = session.scalar(
        select(LocalCredential).where(LocalCredential.user_id == principal.user_id)
    )
    return SessionResponse(
        user=_serialize_session_user(
            session,
            principal,
            full_name=cred.full_name if cred is not None else None,
            verified=cred.email_verified_at is not None if cred is not None else False,
        ),
        csrf_token=auth_session.csrf_token,
        auth_method="cookie",
    )


@router.get("/csrf", response_model=None)
def get_csrf_token(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> dict[str, str] | JSONResponse:
    """Return CSRF token for the active cookie session."""
    cookie_result = _resolve_cookie_session_human(request, session, require_csrf=False)
    if cookie_result is None:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Not authenticated."},
        )
    return {"csrf_token": cookie_result[1].csrf_token}


@router.post("/logout")
def logout_local_user(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_request_settings)],
    session: Annotated[Session, Depends(get_db_session)],
) -> dict[str, str]:
    """Revoke active server-side session (if present) and clear auth cookies."""
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_cookie and raw_cookie.strip():
        token_hash = hash_session_token(raw_cookie.strip())
        auth_session = session.scalar(
            select(AuthSession).where(AuthSession.token_hash == token_hash)
        )
        if auth_session is not None and auth_session.revoked_at is None:
            auth_session.revoked_at = datetime.now(UTC)
            session.commit()
    _clear_auth_cookies(response, secure=settings.APP_ENV == "production")
    return {"status": "signed_out"}
