"""Unit tests for stdlib scrypt password hashing, local auth routes, CSRF, and rate limits."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pydantic import SecretStr

from studyreg.api.main import create_app
from studyreg.api.routes import auth as auth_route
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.security.passwords import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_password,
    hash_session_token,
    normalize_email,
    validate_password_policy,
    verify_csrf_token,
    verify_password,
)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        SECRET_KEY=SecretStr("local-auth-test-secret-key-32bytes!"),
        DATABASE_PASS=SecretStr("local-auth-db-pass"),
        MIGRATION_PASS=SecretStr("local-auth-mig-pass"),
        APP_ENV="development",
        AUTH_PROVIDER="oidc",
        OIDC_ISSUER_URL=None,
        OIDC_AUDIENCE=None,
    )


def test_password_hashing_and_policy() -> None:
    pw = "ValidPass2026!"
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1.startswith("scrypt$")
    assert h1 != h2  # unique random salt per hash
    assert verify_password(pw, h1) is True
    assert verify_password("WrongPass2026!", h1) is False
    assert verify_password(pw, "corrupt-hash") is False

    assert normalize_email("  Ada@HTW-Berlin.DE ") == "ada@htw-berlin.de"
    for bad in ("not-an-email", "a@b", ""):
        try:
            normalize_email(bad)
            raise AssertionError(f"Expected ValueError for {bad!r}")
        except ValueError:
            pass

    for weak in ("short1", "onlyletterslong", "123456789012"):
        try:
            validate_password_policy(weak)
            raise AssertionError(f"Expected ValueError for {weak!r}")
        except ValueError:
            pass
    validate_password_policy("ValidPass2026!")

    t = generate_csrf_token()
    assert verify_csrf_token(t, t) is True
    assert verify_csrf_token("wrong", t) is False
    assert verify_csrf_token(None, t) is False
    assert len(hash_session_token("abc")) == 64


def test_auth_config_and_register_validation_and_role_escalation_blocked() -> None:
    auth_route._REGISTER_RATE_LIMITER.reset()
    app = create_app(_settings())
    fake_session = MagicMock()
    fake_session.scalar.return_value = None
    app.dependency_overrides[get_db_session] = lambda: fake_session
    client = TestClient(app)

    cfg = client.get("/api/v1/auth/config")
    assert cfg.status_code == 200
    assert cfg.json() == {
        "local_auth_enabled": True,
        "oidc_enabled": False,
        "email_verification_enabled": False,
        "password_reset_enabled": False,
    }

    # Attempt privilege escalation via extra field -> 422 (extra='forbid')
    esc = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Mallory",
            "email": "mallory@htw-berlin.de",
            "password": "ValidPassword1!",
            "confirm_password": "ValidPassword1!",
            "accept_terms": True,
            "role": "platform_admin",
        },
    )
    assert esc.status_code == 422

    # Weak password -> 422
    weak = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Ada Student",
            "email": "ada@htw-berlin.de",
            "password": "short",
            "confirm_password": "short",
            "accept_terms": True,
        },
    )
    assert weak.status_code == 422

    # Terms not accepted -> 422
    no_terms = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Ada Student",
            "email": "ada@htw-berlin.de",
            "password": "ValidPassword1!",
            "confirm_password": "ValidPassword1!",
            "accept_terms": False,
        },
    )
    assert no_terms.status_code == 422

    # Duplicate email -> 409
    fake_session.scalar.return_value = MagicMock(id=uuid.uuid4())
    dup = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Ada Student",
            "email": "ada@htw-berlin.de",
            "password": "ValidPassword1!",
            "confirm_password": "ValidPassword1!",
            "accept_terms": True,
        },
    )
    assert dup.status_code == 409


def test_login_generic_errors_cookie_csrf_and_rate_limit() -> None:
    auth_route._LOGIN_RATE_LIMITER.reset()
    app = create_app(_settings())
    fake_session = MagicMock()
    app.dependency_overrides[get_db_session] = lambda: fake_session
    client = TestClient(app)

    # Unknown account -> generic 401
    fake_session.scalar.return_value = None
    r_unk = client.post(
        "/api/v1/auth/login",
        json={"email": "unknown@htw-berlin.de", "password": "SomePassword1!"},
    )
    assert r_unk.status_code == 401
    assert r_unk.json()["detail"] == "Invalid email or password."

    # Wrong password -> identical generic 401
    uid = uuid.uuid4()
    cred = MagicMock(
        user_id=uid,
        email="ada@htw-berlin.de",
        full_name="Ada",
        password_hash=hash_password("CorrectPass1!"),
        email_verified_at=None,
    )
    fake_session.scalar.return_value = cred
    r_bad = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@htw-berlin.de", "password": "WrongPassword1!"},
    )
    assert r_bad.status_code == 401
    assert r_bad.json()["detail"] == "Invalid email or password."

    # Valid login sets HttpOnly session cookie + CSRF cookie
    user = MagicMock(id=uid, global_role=None, is_active=True)
    fake_session.get.return_value = user
    fake_session.execute.return_value.all.return_value = []
    r_ok = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@htw-berlin.de", "password": "CorrectPass1!"},
    )
    assert r_ok.status_code == 200
    assert SESSION_COOKIE_NAME in r_ok.cookies
    assert CSRF_COOKIE_NAME in r_ok.cookies
    assert "password_hash" not in r_ok.text
    assert "CorrectPass1!" not in r_ok.text
    set_cookie_headers = r_ok.headers.get_list("set-cookie")
    session_hdr = next(h for h in set_cookie_headers if h.startswith(f"{SESSION_COOKIE_NAME}="))
    assert "httponly" in session_hdr.lower()
    assert "samesite=lax" in session_hdr.lower()

    # Rate limit triggers 429 on repeated attempts
    auth_route._LOGIN_RATE_LIMITER.reset()
    for _ in range(10):
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "ada@htw-berlin.de", "password": "WrongPassword1!"},
        )
        assert resp.status_code == 401
    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@htw-berlin.de", "password": "WrongPassword1!"},
    )
    assert blocked.status_code == 429
    auth_route._LOGIN_RATE_LIMITER.reset()


def test_expired_or_revoked_cookie_session_rejected() -> None:
    app = create_app(_settings())
    fake_session = MagicMock()
    app.dependency_overrides[get_db_session] = lambda: fake_session
    client = TestClient(app)

    fake_session.scalar.return_value = MagicMock(
        user_id=uuid.uuid4(),
        token_hash=hash_session_token("expired-token"),
        csrf_token=generate_csrf_token(),
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
        revoked_at=None,
    )
    client.cookies.set(SESSION_COOKIE_NAME, "expired-token")
    r_exp = client.get("/api/v1/auth/session")
    assert r_exp.status_code == 401
