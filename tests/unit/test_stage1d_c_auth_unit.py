"""Unit tests for Phase 1D-C Settings, IdentityProviders, Resolution, AuthZ, and FastAPI."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from unittest.mock import MagicMock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jwt.utils import base64url_encode
from pydantic import ValidationError

from studyreg.api import main as api_main
from studyreg.api.dependencies import (
    get_current_human_principal,
    get_current_worker_principal,
    get_identity_resolution_service,
    get_optional_principal,
    make_program_access_dependency,
    make_worker_scope_dependency,
    require_platform_admin,
    require_program_access,
    require_program_coordinator,
)
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.domain import EMPTY_CORPUS_FINGERPRINT, RegulationVisibility
from studyreg.models import (
    GlobalRole,
    MembershipStatus,
    ProgramMembershipRole,
    User,
    UserProgramMembership,
)
from studyreg.repositories import UserProgramMembershipRepository, UserRepository
from studyreg.security import (
    MAX_BEARER_TOKEN_BYTES,
    AnonymousAccessDeniedError,
    AnonymousPrincipal,
    AuthenticationError,
    AuthenticationUnavailableError,
    AuthorizationPolicy,
    CoordinatorAuthorizationError,
    DevTokenIdentityProvider,
    HumanPrincipal,
    InactiveUserError,
    InstitutionWideForbiddenError,
    OIDCJWKSIdentityProvider,
    OIDCWorkerIdentityProvider,
    PlatformAdminRequiredError,
    ProgramAccessDeniedError,
    ProgramMembershipGrant,
    VerifiedExternalIdentity,
    VisibilityDeniedError,
    WorkerAuthorizationError,
    WorkerServicePrincipal,
    issue_dev_token,
)
from studyreg.services import IdentityResolutionService

pytestmark = pytest.mark.unit


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI Auth Test",
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "unit-test-app-secret-key-2026",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "UnitTestDbPass#123",
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "UnitTestMigPass#456",
        "DEV_AUTH_SECRET": "dev-signing-secret-at-least-16-bytes",
    }
    data.update(overrides)
    return Settings(**data)


def _generate_rsa_jwk_pair(kid: str) -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_numbers = private_key.public_key().public_numbers()

    def _to_b64_uint(val: int) -> str:
        length = (val.bit_length() + 7) // 8
        return base64url_encode(val.to_bytes(length, "big")).decode("ascii")

    jwk = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": _to_b64_uint(pub_numbers.n),
        "e": _to_b64_uint(pub_numbers.e),
    }
    return private_key, jwk


def _sign_rsa_jwt(
    private_key: Any,
    *,
    kid: str | None = "k1",
    issuer: str = "https://idp.example.org",
    audience: str | list[str] = "studyreg-api",
    subject: str | None = "ext-user-1",
    exp: datetime | None = None,
    nbf: datetime | None = None,
    algorithm: str = "RS256",
    extra_headers: dict[str, Any] | None = None,
    extra_claims: dict[str, Any] | None = None,
    omit_exp: bool = False,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "iat": int(now.timestamp()),
    }
    if subject is not None:
        payload["sub"] = subject
    if not omit_exp:
        payload["exp"] = int((exp or (now + timedelta(minutes=10))).timestamp())
    if nbf is not None:
        payload["nbf"] = int(nbf.timestamp())
    if extra_claims:
        payload.update(extra_claims)

    headers: dict[str, Any] = {}
    if kid is not None:
        headers["kid"] = kid
    if extra_headers:
        headers.update(extra_headers)
    return jwt.encode(payload, private_key, algorithm=algorithm, headers=headers)


# ------------------------------------------------------------------
# Settings Validation Tests
# ------------------------------------------------------------------


def test_auth_settings_validation_and_secret_protection() -> None:
    """Validate AUTH_PROVIDER rules, URL hardening, clock skew cap, and masking."""
    dev_cfg = _make_settings(AUTH_PROVIDER="DEV")
    assert dev_cfg.AUTH_PROVIDER == "dev"
    assert dev_cfg.AUTH_ALLOW_ANONYMOUS_PUBLIC is False
    assert "dev-signing-secret-at-least-16-bytes" not in repr(dev_cfg)
    assert "dev-signing-secret-at-least-16-bytes" not in dev_cfg.model_dump_json()

    # Production forbids AUTH_PROVIDER="dev"
    with pytest.raises(ValidationError, match="AUTH_PROVIDER='dev'"):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            AUTH_PROVIDER="dev",
        )

    # Production requires AUTH_PROVIDER='oidc' with both OIDC_ISSUER_URL and OIDC_AUDIENCE
    with pytest.raises(ValidationError, match="OIDC_ISSUER_URL and OIDC_AUDIENCE are required"):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            AUTH_PROVIDER="oidc",
            OIDC_ISSUER_URL=None,
            OIDC_AUDIENCE=None,
        )
    with pytest.raises(ValidationError):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            AUTH_PROVIDER="oidc",
            OIDC_ISSUER_URL="https://idp.example.org",
            OIDC_AUDIENCE=None,
        )
    with pytest.raises(ValidationError):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            AUTH_PROVIDER="oidc",
            OIDC_ISSUER_URL=None,
            OIDC_AUDIENCE="studyreg-api",
        )
    prod_ok = _make_settings(
        APP_ENV="production",
        DEBUG=False,
        SECRET_KEY="prod-strong-random-secret-key-2026",
        AUTH_PROVIDER="oidc",
        OIDC_ISSUER_URL="https://idp.example.org",
        OIDC_AUDIENCE="studyreg-api",
        WORKER_OIDC_AUDIENCE=None,
    )
    assert prod_ok.OIDC_ISSUER_URL == "https://idp.example.org"
    assert prod_ok.OIDC_AUDIENCE == "studyreg-api"
    assert prod_ok.WORKER_OIDC_AUDIENCE is None
    with pytest.raises(AuthenticationUnavailableError):
        from studyreg.security import create_worker_identity_provider

        create_worker_identity_provider(prod_ok)

    # Development and test environments keep OIDC optional when unconfigured
    for env_name in ("development", "test"):
        non_prod = _make_settings(APP_ENV=env_name, AUTH_PROVIDER="oidc")
        assert non_prod.OIDC_ISSUER_URL is None
        assert non_prod.OIDC_AUDIENCE is None

    # Clock skew capped at 60s
    with pytest.raises(ValidationError):
        _make_settings(OIDC_CLOCK_SKEW_SECONDS=61)
    with pytest.raises(ValidationError):
        _make_settings(OIDC_CLOCK_SKEW_SECONDS=True)

    # Production requires HTTPS for OIDC issuer/JWKS
    with pytest.raises(ValidationError, match="OIDC_ISSUER_URL"):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            OIDC_ISSUER_URL="http://idp.example.org",
            OIDC_AUDIENCE="studyreg-api",
        )

    # Credentials, query params, and fragments rejected cleanly without leaking values
    for bad_url in (
        "https://user:pass@idp.example.org",
        "https://idp.example.org/realm?foo=bar",
        "https://idp.example.org/realm#frag",
        "ftp://idp.example.org",
    ):
        with pytest.raises(ValidationError) as exc_info:
            _make_settings(OIDC_ISSUER_URL=bad_url, OIDC_AUDIENCE="studyreg-api")
        assert bad_url not in str(exc_info.value)

    # Incomplete pairing & worker audience collisions rejected
    with pytest.raises(ValidationError):
        _make_settings(OIDC_ISSUER_URL="https://idp.example.org", OIDC_AUDIENCE=None)
    with pytest.raises(ValidationError):
        _make_settings(
            OIDC_ISSUER_URL="https://idp.example.org",
            OIDC_AUDIENCE="same-aud",
            WORKER_OIDC_AUDIENCE="same-aud",
        )
    with pytest.raises(ValidationError, match="DEV_AUTH_SECRET"):
        _make_settings(DEV_AUTH_SECRET="REPLACE_WITH_SECRET")

    parsed_list_cfg = _make_settings(
        WORKER_ALLOWED_CLIENT_IDS="worker-a, worker-b ,worker-a",
        WORKER_ALLOWED_SCOPES='["worker:ingest", "worker:reconcile"]',
    )
    assert parsed_list_cfg.WORKER_ALLOWED_CLIENT_IDS == ["worker-a", "worker-b"]
    assert parsed_list_cfg.WORKER_ALLOWED_SCOPES == ["worker:ingest", "worker:reconcile"]


# ------------------------------------------------------------------
# OIDC JWKS, Dev, and Worker IdentityProvider Tests
# ------------------------------------------------------------------


def test_oidc_jwks_provider_validation_rotation_caching_and_failures() -> None:
    """Verify OIDC JWT cryptographic validation, cache reuse, rotation, and 503 handling."""
    priv_k1, jwk_k1 = _generate_rsa_jwk_pair("k1")
    priv_k2, jwk_k2 = _generate_rsa_jwk_pair("k2")
    issuer = "https://idp.example.org"
    jwks_url = "https://idp.example.org/protocol/openid-connect/certs"

    jwks_fetches = 0
    discovery_fetches = 0
    active_keys = [jwk_k1]
    fail_remote = False
    mono_now = 100.0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal jwks_fetches, discovery_fetches
        if fail_remote:
            return httpx.Response(503, json={"error": "unavailable"})
        if request.url.path.endswith("/.well-known/openid-configuration"):
            discovery_fetches += 1
            return httpx.Response(200, json={"issuer": issuer, "jwks_uri": jwks_url})
        if str(request.url) == jwks_url:
            jwks_fetches += 1
            return httpx.Response(200, json={"keys": list(active_keys)})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    provider = OIDCJWKSIdentityProvider(
        issuer_url=issuer,
        audience="studyreg-api",
        jwks_url=None,
        jwks_cache_ttl_seconds=300,
        clock_skew_seconds=30,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
        monotonic_clock=lambda: mono_now,
    )

    now = datetime.now(UTC)
    valid_token = _sign_rsa_jwt(priv_k1, kid="k1", issuer=issuer, audience="studyreg-api")
    ident = provider.verify_bearer_token(valid_token, now=now)
    assert ident.issuer == issuer
    assert ident.external_subject == "ext-user-1"
    assert discovery_fetches == 1
    assert jwks_fetches == 1

    # Second call within TTL hits JWKS cache with zero additional fetches
    mono_now += 60.0
    provider.verify_bearer_token(valid_token, now=now)
    assert jwks_fetches == 1

    # Unknown kid ("k2") after key rotation triggers JWKS refresh cleanly
    active_keys = [jwk_k1, jwk_k2]
    rotated_token = _sign_rsa_jwt(priv_k2, kid="k2", issuer=issuer, audience="studyreg-api")
    ident2 = provider.verify_bearer_token(rotated_token, now=now)
    assert ident2.external_subject == "ext-user-1"
    assert jwks_fetches == 2

    # Cache TTL expiry triggers refresh cleanly
    mono_now += 400.0
    provider.verify_bearer_token(rotated_token, now=now)
    assert jwks_fetches == 3

    # Security rejections -> AuthenticationError (401)
    other_priv, _ = _generate_rsa_jwk_pair("k1")
    hs_confusion_token = jwt.encode(
        {
            "iss": issuer,
            "aud": "studyreg-api",
            "sub": "attacker",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        "symmetric-confusion-secret",
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    alg_none_token = jwt.encode(
        {
            "iss": issuer,
            "aud": "studyreg-api",
            "sub": "attacker",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        None,
        algorithm="none",
        headers={"kid": "k1"},
    )

    bad_tokens = [
        _sign_rsa_jwt(other_priv, kid="k1"),  # wrong signature
        _sign_rsa_jwt(priv_k1, kid="k1", issuer="https://evil.example.org"),  # wrong iss
        _sign_rsa_jwt(priv_k1, kid="k1", audience="wrong-aud"),  # wrong aud
        _sign_rsa_jwt(priv_k1, kid="k1", subject=None),  # missing sub
        _sign_rsa_jwt(priv_k1, kid="k1", omit_exp=True),  # missing exp
        _sign_rsa_jwt(priv_k1, kid="k1", exp=now - timedelta(seconds=31)),  # expired > skew
        _sign_rsa_jwt(priv_k1, kid="k1", nbf=now + timedelta(seconds=31)),  # future nbf
        _sign_rsa_jwt(priv_k1, kid=None),  # missing kid
        _sign_rsa_jwt(priv_k1, kid="k1", extra_headers={"jku": "https://evil/jwks"}),  # jku
        _sign_rsa_jwt(priv_k1, kid="k1", extra_headers={"x5u": "https://evil/cert"}),  # x5u
        hs_confusion_token,
        alg_none_token,
        "not-a-jwt",
        "a." * (MAX_BEARER_TOKEN_BYTES + 1),
    ]
    for bad in bad_tokens:
        with pytest.raises(AuthenticationError) as err:
            provider.verify_bearer_token(bad, now=now)
        assert jwks_url not in str(err.value)

    # Provider timeout / 503 during unknown kid refresh raises AuthenticationUnavailableError (503)
    fail_remote = True
    unrecognized_kid_tok = _sign_rsa_jwt(priv_k1, kid="k-new")
    with pytest.raises(AuthenticationUnavailableError) as unavail:
        provider.verify_bearer_token(unrecognized_kid_tok, now=now)
    assert jwks_url not in str(unavail.value)


def test_dev_provider_and_worker_identity_separation() -> None:
    """Dev provider blocks production; worker OIDC rejects dev and human tokens cleanly."""
    with pytest.raises(AuthenticationUnavailableError):
        DevTokenIdentityProvider(
            app_env="production",
            signing_secret="secret-at-least-16-chars",
            issuer="https://dev-auth.studyreg.local",
            audience="studyreg-api-dev",
        )

    priv_w, jwk_w = _generate_rsa_jwk_pair("wk1")
    jwks_url = "https://idp.example.org/jwks"
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"keys": [jwk_w]}))

    human_oidc = OIDCJWKSIdentityProvider(
        issuer_url="https://idp.example.org",
        audience="studyreg-api",
        jwks_url=jwks_url,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )
    worker_oidc = OIDCJWKSIdentityProvider(
        issuer_url="https://idp.example.org",
        audience="studyreg-worker-api",
        jwks_url=jwks_url,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )
    worker_provider = OIDCWorkerIdentityProvider(
        oidc_provider=worker_oidc,
        allowed_client_ids=["ingestion-worker-1"],
        allowed_scopes=["worker:ingest"],
    )

    valid_worker_tok = _sign_rsa_jwt(
        priv_w,
        kid="wk1",
        issuer="https://idp.example.org",
        audience="studyreg-worker-api",
        subject="svc-ingestion-01",
        extra_claims={
            "client_id": "ingestion-worker-1",
            "scope": "worker:ingest unrelated:extra",
        },
    )
    principal = worker_provider.verify_worker_token(valid_worker_tok)
    assert isinstance(principal, WorkerServicePrincipal)
    assert principal.client_id == "ingestion-worker-1"
    # Narrow scope filter strips unrecognized extra scopes
    assert principal.scopes == frozenset({"worker:ingest"})

    # Human verifier rejects worker token (wrong audience)
    with pytest.raises(AuthenticationError):
        human_oidc.verify_bearer_token(valid_worker_tok)

    # Worker verifier rejects human token and unauthorized clients/dev tokens
    human_tok = _sign_rsa_jwt(priv_w, kid="wk1", audience="studyreg-api")
    with pytest.raises(AuthenticationError):
        worker_provider.verify_worker_token(human_tok)

    wrong_client_tok = _sign_rsa_jwt(
        priv_w,
        kid="wk1",
        audience="studyreg-worker-api",
        extra_claims={"client_id": "rogue-client", "scope": "worker:ingest"},
    )
    with pytest.raises(AuthenticationError):
        worker_provider.verify_worker_token(wrong_client_tok)

    missing_scope_tok = _sign_rsa_jwt(
        priv_w,
        kid="wk1",
        audience="studyreg-worker-api",
        extra_claims={"client_id": "ingestion-worker-1", "scope": "read:only"},
    )
    with pytest.raises(AuthenticationError):
        worker_provider.verify_worker_token(missing_scope_tok)

    dev_tok = issue_dev_token(
        signing_secret="dev-signing-secret-at-least-16-bytes",
        subject="dev-worker-attempt",
        audience="studyreg-worker-api",
    )
    with pytest.raises(AuthenticationError):
        worker_provider.verify_worker_token(dev_tok)


# ------------------------------------------------------------------
# IdentityResolutionService & AuthorizationPolicy Tests
# ------------------------------------------------------------------


def test_identity_resolution_ignores_untrusted_claims_and_rejects_inactive_users() -> None:
    """First login creates unprivileged User; repeated login reuses user; inactive fails."""
    now = datetime.now(UTC)
    prog_id = uuid.uuid4()
    inst_id = uuid.uuid4()
    user_id = uuid.uuid4()

    db_user = User(
        id=user_id,
        issuer="https://idp.example.org",
        external_subject="sub-123",
        global_role=None,
        is_active=True,
    )
    grant = UserProgramMembership(
        id=uuid.uuid4(),
        user_id=user_id,
        study_program_id=prog_id,
        role=ProgramMembershipRole.STUDENT.value,
        status=MembershipStatus.ACTIVE.value,
        granted_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=30),
    )

    user_repo = MagicMock(spec=UserRepository)
    mem_repo = MagicMock(spec=UserProgramMembershipRepository)
    service = IdentityResolutionService(user_repo=user_repo, membership_repo=mem_repo)
    session = MagicMock()

    user_repo.get_or_create_by_identity.return_value = (db_user, True)
    mem_repo.get_active_for_user.return_value = [(grant, inst_id)]

    verified = VerifiedExternalIdentity(
        issuer="https://idp.example.org",
        external_subject="sub-123",
        expires_at=now + timedelta(minutes=10),
        scopes=frozenset({"platform_admin", "admin"}),
    )
    principal, created = service.resolve_human_principal(session, verified, now_utc=now)
    assert created is True
    assert principal.global_role is None
    assert principal.is_platform_admin is False
    assert len(principal.memberships) == 1
    assert principal.memberships[0].role is ProgramMembershipRole.STUDENT
    session.commit.assert_not_called()

    # Inactive DB user cannot authenticate even with valid token
    db_user.is_active = False
    with pytest.raises(InactiveUserError):
        service.resolve_human_principal(session, verified, now_utc=now)


def test_authorization_policy_across_all_roles_statuses_and_principals() -> None:
    """Exhaustively test 4 human roles, statuses/expiry, multi-program, worker, and guest."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_mpmd = uuid.uuid4()
    prog_mbs = uuid.uuid4()
    prog_other = uuid.uuid4()
    policy = AuthorizationPolicy()

    def _grant(
        pid: uuid.UUID,
        role: ProgramMembershipRole,
        status: MembershipStatus = MembershipStatus.ACTIVE,
        expires_at: datetime | None = None,
    ) -> ProgramMembershipGrant:
        return ProgramMembershipGrant(
            study_program_id=pid,
            institution_id=inst_id,
            role=role,
            status=status,
            granted_at=now - timedelta(days=5),
            expires_at=expires_at,
        )

    admin = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="https://idp.example.org",
        external_subject="admin",
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=now + timedelta(hours=1),
    )
    student = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="https://idp.example.org",
        external_subject="student",
        global_role=None,
        is_active=True,
        memberships=(
            _grant(prog_mpmd, ProgramMembershipRole.STUDENT),
            _grant(prog_mbs, ProgramMembershipRole.STUDENT, expires_at=now - timedelta(seconds=1)),
        ),
        token_expires_at=now + timedelta(hours=1),
    )
    faculty = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="https://idp.example.org",
        external_subject="faculty",
        global_role=None,
        is_active=True,
        memberships=(
            _grant(prog_mpmd, ProgramMembershipRole.FACULTY),
            _grant(prog_mbs, ProgramMembershipRole.FACULTY, status=MembershipStatus.SUSPENDED),
        ),
        token_expires_at=now + timedelta(hours=1),
    )
    coordinator = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="https://idp.example.org",
        external_subject="coord",
        global_role=None,
        is_active=True,
        memberships=(
            _grant(prog_mpmd, ProgramMembershipRole.PROGRAM_COORDINATOR),
            _grant(prog_mbs, ProgramMembershipRole.STUDENT),
            _grant(
                prog_other,
                ProgramMembershipRole.PROGRAM_COORDINATOR,
                status=MembershipStatus.REVOKED,
            ),
        ),
        token_expires_at=now + timedelta(hours=1),
    )
    worker = WorkerServicePrincipal(
        issuer="https://idp.example.org",
        service_subject="worker-1",
        client_id="ingestion-worker-1",
        scopes=frozenset({"worker:ingest"}),
        token_expires_at=now + timedelta(hours=1),
    )
    anon = AnonymousPrincipal()

    # Platform admin: all programs, all visibilities, institution_wide
    policy.require_platform_admin(admin)
    policy.require_institution_wide_write_access(admin)
    policy.require_multi_program_write_access(admin, study_program_ids=[prog_mpmd, prog_other])
    for vis in RegulationVisibility:
        policy.require_visibility_access(admin, study_program_id=prog_other, visibility=vis)

    # Student: public + program_members on active program; denied staff/admin & expired program
    assert policy.permitted_visibilities_for_program(
        student,
        study_program_id=prog_mpmd,
        at_time=now,
    ) == frozenset({RegulationVisibility.PUBLIC, RegulationVisibility.PROGRAM_MEMBERS})
    with pytest.raises(VisibilityDeniedError):
        policy.require_visibility_access(
            student,
            study_program_id=prog_mpmd,
            visibility=RegulationVisibility.STAFF_ONLY,
            at_time=now,
        )
    with pytest.raises(VisibilityDeniedError):
        policy.require_visibility_access(
            student,
            study_program_id=prog_mpmd,
            visibility=RegulationVisibility.ADMIN_ONLY,
            at_time=now,
        )
    with pytest.raises(ProgramAccessDeniedError):
        policy.require_program_access(student, study_program_id=prog_mbs, at_time=now)

    # Faculty: up to staff_only on active program; denied admin_only and suspended program
    policy.require_visibility_access(
        faculty,
        study_program_id=prog_mpmd,
        visibility=RegulationVisibility.STAFF_ONLY,
        at_time=now,
    )
    with pytest.raises(VisibilityDeniedError):
        policy.require_visibility_access(
            faculty,
            study_program_id=prog_mpmd,
            visibility=RegulationVisibility.ADMIN_ONLY,
            at_time=now,
        )
    with pytest.raises(ProgramAccessDeniedError):
        policy.require_program_access(faculty, study_program_id=prog_mbs, at_time=now)

    # Coordinator: assigned coordinator write on prog_mpmd only (not mbs/other/inst_wide)
    with pytest.raises(PlatformAdminRequiredError):
        policy.require_platform_admin(student)
    policy.require_program_coordinator(coordinator, study_program_id=prog_mpmd, at_time=now)
    policy.require_multi_program_write_access(
        coordinator,
        study_program_ids=[prog_mpmd],
        at_time=now,
    )
    with pytest.raises(CoordinatorAuthorizationError):
        policy.require_program_coordinator(coordinator, study_program_id=prog_mbs, at_time=now)
    with pytest.raises(CoordinatorAuthorizationError):
        policy.require_multi_program_write_access(
            coordinator,
            study_program_ids=[prog_mpmd, prog_mbs],
            at_time=now,
        )
    with pytest.raises(CoordinatorAuthorizationError):
        policy.require_program_coordinator(coordinator, study_program_id=prog_other, at_time=now)
    with pytest.raises(InstitutionWideForbiddenError):
        policy.require_institution_wide_write_access(coordinator)
    with pytest.raises(VisibilityDeniedError):
        policy.require_visibility_access(
            coordinator,
            study_program_id=prog_mpmd,
            visibility=RegulationVisibility.ADMIN_ONLY,
            at_time=now,
        )

    # Worker: restricted scopes only; zero human access
    policy.require_worker_scope(worker, required_scopes=["worker:ingest"])
    with pytest.raises(WorkerAuthorizationError):
        policy.require_worker_scope(worker, required_scopes=["worker:reconcile"])
    with pytest.raises(WorkerAuthorizationError):
        policy.require_platform_admin(worker)
    with pytest.raises(WorkerAuthorizationError):
        policy.require_program_access(worker, study_program_id=prog_mpmd, allow_public_only=True)
    with pytest.raises(WorkerAuthorizationError):
        policy.require_worker_scope(admin, required_scopes=["worker:ingest"])

    # Anonymous: public only when allowed, rejected on program access by default & writes
    policy.require_visibility_access(
        anon,
        study_program_id=prog_mpmd,
        visibility=RegulationVisibility.PUBLIC,
    )
    policy.require_program_access(anon, study_program_id=prog_mpmd, allow_public_only=True)
    with pytest.raises(AnonymousAccessDeniedError):
        policy.require_program_access(anon, study_program_id=prog_mpmd, allow_public_only=False)
    with pytest.raises(VisibilityDeniedError):
        policy.require_visibility_access(
            anon,
            study_program_id=prog_mpmd,
            visibility=RegulationVisibility.PROGRAM_MEMBERS,
        )
    with pytest.raises(AnonymousAccessDeniedError):
        policy.require_platform_admin(anon)


# ------------------------------------------------------------------
# FastAPI Authentication Dependencies Tests
# ------------------------------------------------------------------


def _build_dependency_test_app(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    *,
    db_user: User | None = None,
    newly_provisioned: bool = False,
) -> tuple[FastAPI, MagicMock]:
    class _DummyEngine:
        def dispose(self) -> None:
            return None

    mock_session = MagicMock()
    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda _eng: lambda: mock_session)

    app = api_main.create_app(settings)
    app.dependency_overrides[get_db_session] = lambda: mock_session

    if db_user is not None:
        prog_id = uuid.uuid4()
        membership_grant = (
            ProgramMembershipGrant(
                study_program_id=prog_id,
                institution_id=uuid.uuid4(),
                role=ProgramMembershipRole.PROGRAM_COORDINATOR,
                status=MembershipStatus.ACTIVE,
                granted_at=datetime.now(UTC) - timedelta(days=1),
            ),
        )
        fake_resolver = MagicMock(spec=IdentityResolutionService)
        if not db_user.is_active:
            from studyreg.security import InactiveUserError as _Inactive

            fake_resolver.resolve_human_principal.side_effect = _Inactive("deactivated")
        else:
            role_enum = GlobalRole(db_user.global_role) if db_user.global_role else None
            fake_resolver.resolve_human_principal.return_value = (
                HumanPrincipal(
                    user_id=db_user.id,
                    issuer=db_user.issuer,
                    external_subject=db_user.external_subject,
                    global_role=role_enum,
                    is_active=db_user.is_active,
                    memberships=membership_grant if role_enum is None else (),
                    token_expires_at=datetime.now(UTC) + timedelta(minutes=10),
                ),
                newly_provisioned,
            )
        app.dependency_overrides[get_identity_resolution_service] = lambda: fake_resolver

    @app.get("/_test/human")
    def _human_route(principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)]):
        return {"user_id": str(principal.user_id), "admin": principal.is_platform_admin}

    @app.get("/_test/optional")
    def _optional_route(
        principal: Annotated[HumanPrincipal | AnonymousPrincipal, Depends(get_optional_principal)],
    ):
        return {"anonymous": isinstance(principal, AnonymousPrincipal)}

    @app.get("/_test/admin", dependencies=[Depends(require_platform_admin)])
    def _admin_route() -> dict[str, str]:
        return {"ok": "admin"}

    @app.get("/_test/programs/{program_id}", dependencies=[Depends(require_program_access)])
    def _prog_route(program_id: uuid.UUID) -> dict[str, str]:
        return {"program_id": str(program_id)}

    @app.get(
        "/_test/public/{program_id}",
        dependencies=[Depends(make_program_access_dependency(allow_public_only=True))],
    )
    def _public_prog_route(program_id: uuid.UUID) -> dict[str, str]:
        return {"public_program_id": str(program_id)}

    @app.get(
        "/_test/coord/{program_id}",
        dependencies=[Depends(require_program_coordinator)],
    )
    def _coord_route(program_id: uuid.UUID) -> dict[str, str]:
        return {"coord_program_id": str(program_id)}

    @app.get(
        "/_test/worker",
        dependencies=[Depends(make_worker_scope_dependency("worker:ingest"))],
    )
    def _worker_route(
        worker: Annotated[WorkerServicePrincipal, Depends(get_current_worker_principal)],
    ) -> dict[str, str]:
        return {"client_id": worker.client_id}

    return app, mock_session


def test_fastapi_auth_dependencies_and_bootstrap_preservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 401/403/503 dependency behavior, no anonymous downgrade, and upload preservation."""
    assert EMPTY_CORPUS_FINGERPRINT
    dev_secret = "dev-signing-secret-at-least-16-bytes"
    settings = _make_settings(AUTH_PROVIDER="dev", DEV_AUTH_SECRET=dev_secret)

    user = User(
        id=uuid.uuid4(),
        issuer=settings.DEV_AUTH_ISSUER,
        external_subject="user-1",
        global_role=None,
        is_active=True,
    )
    app, mock_session = _build_dependency_test_app(
        monkeypatch,
        settings,
        db_user=user,
        newly_provisioned=True,
    )
    valid_tok = issue_dev_token(signing_secret=dev_secret, subject="user-1")

    with TestClient(app) as client:
        # Missing token -> 401 with WWW-Authenticate: Bearer
        r_missing = client.get("/_test/human")
        assert r_missing.status_code == 401
        assert r_missing.headers.get("www-authenticate") == "Bearer"
        assert r_missing.json() == {"detail": "Request failed."}

        # Token in query/cookie never accepted
        assert client.get(f"/_test/human?token={valid_tok}").status_code == 401
        assert (
            client.get("/_test/human", headers={"Cookie": f"access_token={valid_tok}"}).status_code
            == 401
        )

        # Valid token resolves DB principal and commits newly provisioned user explicitly
        r_ok = client.get("/_test/human", headers={"Authorization": f"Bearer {valid_tok}"})
        assert r_ok.status_code == 200
        assert r_ok.json()["user_id"] == str(user.id)
        mock_session.commit.assert_called_once()

        # Non-admin denied platform_admin route (403)
        r_forbidden = client.get("/_test/admin", headers={"Authorization": f"Bearer {valid_tok}"})
        assert r_forbidden.status_code == 403

        # Unaffiliated program denied on coordinator route (403)
        r_other_coord = client.get(
            f"/_test/coord/{uuid.uuid4()}",
            headers={"Authorization": f"Bearer {valid_tok}"},
        )
        assert r_other_coord.status_code == 403

        # Optional principal returns 401 when anonymous access is disabled (default)
        assert client.get("/_test/optional").status_code == 401

        # Existing upload route now uses human OIDC/Dev auth & rejects unauthenticated requests
        r_upload_unauth = client.post("/api/v1/admin/documents/upload")
        assert r_upload_unauth.status_code == 401

        # A valid dev token passes authentication on /admin/documents/upload and fails multipart 422
        r_upload_authed = client.post(
            "/api/v1/admin/documents/upload",
            headers={"Authorization": f"Bearer {valid_tok}"},
        )
        assert r_upload_authed.status_code == 422

    # Explicitly enable anonymous public mode: missing header -> anonymous, bad token -> STILL 401
    anon_settings = _make_settings(
        AUTH_PROVIDER="dev",
        DEV_AUTH_SECRET=dev_secret,
        AUTH_ALLOW_ANONYMOUS_PUBLIC=True,
    )
    anon_app, _ = _build_dependency_test_app(monkeypatch, anon_settings, db_user=user)
    with TestClient(anon_app) as client:
        r_anon = client.get("/_test/optional")
        assert r_anon.status_code == 200
        assert r_anon.json() == {"anonymous": True}

        r_public = client.get(f"/_test/public/{uuid.uuid4()}")
        assert r_public.status_code == 200

        r_strict_prog = client.get(f"/_test/programs/{uuid.uuid4()}")
        assert r_strict_prog.status_code == 403

        # Invalid or expired bearer token MUST NOT downgrade to anonymous
        r_bad_tok = client.get(
            "/_test/optional",
            headers={"Authorization": "Bearer malformed.invalid.token"},
        )
        assert r_bad_tok.status_code == 401
        assert r_bad_tok.headers.get("www-authenticate") == "Bearer"

    # Unconfigured OIDC returns sanitized 503
    unconfigured_oidc = _make_settings(AUTH_PROVIDER="oidc", OIDC_ISSUER_URL=None)
    unconf_app, _ = _build_dependency_test_app(monkeypatch, unconfigured_oidc, db_user=user)
    with TestClient(unconf_app) as client:
        r_503 = client.get("/_test/human", headers={"Authorization": f"Bearer {valid_tok}"})
        assert r_503.status_code == 503

        # Worker dependency also fails closed with 503 when unconfigured
        r_worker_503 = client.get(
            "/_test/worker",
            headers={"Authorization": f"Bearer {valid_tok}"},
        )
        assert r_worker_503.status_code == 503

    # Worker dependency succeeds with worker OIDC provider and rejects missing scope
    priv_w, jwk_w = _generate_rsa_jwk_pair("wf1")
    worker_transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"keys": [jwk_w]}))
    worker_oidc = OIDCJWKSIdentityProvider(
        issuer_url="https://idp.example.org",
        audience="studyreg-worker-api",
        jwks_url="https://idp.example.org/jwks",
        http_client_factory=lambda t: httpx.Client(transport=worker_transport, timeout=t),
    )
    worker_app, _ = _build_dependency_test_app(
        monkeypatch,
        _make_settings(AUTH_PROVIDER="dev", DEV_AUTH_SECRET=dev_secret),
        db_user=user,
    )

    @worker_app.get(
        "/_test/worker_reconcile",
        dependencies=[Depends(make_worker_scope_dependency("worker:reconcile"))],
    )
    def _worker_reconcile_route() -> dict[str, str]:
        return {"ok": "reconcile"}

    worker_app.state.worker_identity_provider = OIDCWorkerIdentityProvider(
        oidc_provider=worker_oidc,
        allowed_client_ids=["worker-1"],
        allowed_scopes=["worker:ingest", "worker:reconcile"],
    )
    worker_tok = _sign_rsa_jwt(
        priv_w,
        kid="wf1",
        issuer="https://idp.example.org",
        audience="studyreg-worker-api",
        subject="svc-1",
        extra_claims={"client_id": "worker-1", "scope": "worker:ingest"},
    )
    with TestClient(worker_app) as client:
        r_w_ok = client.get(
            "/_test/worker",
            headers={"Authorization": f"Bearer {worker_tok}"},
        )
        assert r_w_ok.status_code == 200
        assert r_w_ok.json() == {"client_id": "worker-1"}

        r_w_403 = client.get(
            "/_test/worker_reconcile",
            headers={"Authorization": f"Bearer {worker_tok}"},
        )
        assert r_w_403.status_code == 403

        # Development human token rejected by worker endpoint (401)
        r_w_dev = client.get(
            "/_test/worker",
            headers={"Authorization": f"Bearer {valid_tok}"},
        )
        assert r_w_dev.status_code == 401
