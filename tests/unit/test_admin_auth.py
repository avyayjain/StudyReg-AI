"""Unit tests for fail-closed admin bearer-token authentication."""

from __future__ import annotations

import logging
import secrets
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from studyreg.api import main as api_main
from studyreg.api.dependencies import get_request_settings, require_admin, verify_admin_bearer_token
from studyreg.config import Settings

pytestmark = pytest.mark.unit

TEST_ADMIN_TOKEN = "ephemeral-admin-token-for-unit-tests-only"


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI Test",
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "api-unit-test-secret-key",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "RuntimeSecretForApi#99",
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "MigrationSecretForApi#88",
        "ADMIN_API_TOKEN": TEST_ADMIN_TOKEN,
    }
    data.update(overrides)
    return Settings(**data)


def _make_protected_test_app(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> FastAPI:
    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda _eng: lambda: None)

    app = api_main.create_app(settings)

    @app.get("/_test_admin_only", dependencies=[Depends(require_admin)])
    def _admin_probe() -> dict[str, str]:
        return {"status": "authorized"}

    return app


def test_settings_admin_token_is_optional_and_masked() -> None:
    """ADMIN_API_TOKEN defaults to None, coerces blanks to None, and masks SecretStr."""
    unset = _make_settings(ADMIN_API_TOKEN=None)
    assert unset.ADMIN_API_TOKEN is None

    blank = _make_settings(ADMIN_API_TOKEN="   ")
    assert blank.ADMIN_API_TOKEN is None

    configured = _make_settings(ADMIN_API_TOKEN=TEST_ADMIN_TOKEN)
    assert isinstance(configured.ADMIN_API_TOKEN, SecretStr)
    assert TEST_ADMIN_TOKEN not in repr(configured)
    assert TEST_ADMIN_TOKEN not in repr(configured.ADMIN_API_TOKEN)


def test_valid_bearer_token_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Valid Authorization: Bearer <token> grants access via constant-time comparison."""
    compare_calls: list[tuple[bytes, bytes]] = []
    real_compare = secrets.compare_digest

    def _spy_compare(a: Any, b: Any) -> bool:
        compare_calls.append((bytes(a), bytes(b)))
        return real_compare(a, b)

    monkeypatch.setattr(secrets, "compare_digest", _spy_compare)
    app = _make_protected_test_app(monkeypatch, _make_settings())

    with caplog.at_level(logging.DEBUG, logger="studyreg"), TestClient(app) as client:
        resp = client.get(
            "/_test_admin_only",
            headers={"Authorization": f"Bearer {TEST_ADMIN_TOKEN}"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "authorized"}
    assert len(compare_calls) == 1
    assert TEST_ADMIN_TOKEN not in caplog.text


def test_missing_wrong_and_malformed_auth_return_401_without_token_leak(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing, wrong, malformed, or alternate-channel credentials fail with 401."""
    app = _make_protected_test_app(monkeypatch, _make_settings())
    wrong_token = "wrong-supplied-secret-value-xyz"

    with caplog.at_level(logging.DEBUG, logger="studyreg"), TestClient(app) as client:
        missing = client.get("/_test_admin_only")
        wrong = client.get(
            "/_test_admin_only",
            headers={"Authorization": f"Bearer {wrong_token}"},
        )
        basic_scheme = client.get(
            "/_test_admin_only",
            headers={"Authorization": f"Basic {TEST_ADMIN_TOKEN}"},
        )
        empty_bearer = client.get(
            "/_test_admin_only",
            headers={"Authorization": "Bearer   "},
        )
        extra_space = client.get(
            "/_test_admin_only",
            headers={"Authorization": f"Bearer {TEST_ADMIN_TOKEN} extra"},
        )
        query_attempt = client.get(
            f"/_test_admin_only?token={TEST_ADMIN_TOKEN}&api_key={TEST_ADMIN_TOKEN}",
        )
        alt_header = client.get(
            "/_test_admin_only",
            headers={"X-API-Key": TEST_ADMIN_TOKEN, "Cookie": f"token={TEST_ADMIN_TOKEN}"},
        )

    for response in (
        missing,
        wrong,
        basic_scheme,
        empty_bearer,
        extra_space,
        query_attempt,
        alt_header,
    ):
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"
        assert response.json() == {"detail": "Request failed."}
        assert TEST_ADMIN_TOKEN not in response.text
        assert wrong_token not in response.text

    studyreg_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name.startswith("studyreg")
    )
    assert TEST_ADMIN_TOKEN not in studyreg_logs
    assert wrong_token not in studyreg_logs
    assert wrong_token not in caplog.text


@pytest.mark.parametrize("token_value", [None, "", "   "])
def test_unconfigured_or_blank_admin_token_fails_closed_with_503(
    token_value: str | None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When ADMIN_API_TOKEN is missing or blank, admin endpoints fail closed with 503."""
    app = _make_protected_test_app(
        monkeypatch,
        _make_settings(ADMIN_API_TOKEN=token_value),
    )

    with caplog.at_level(logging.DEBUG, logger="studyreg"), TestClient(app) as client:
        no_header = client.get("/_test_admin_only")
        with_header = client.get(
            "/_test_admin_only",
            headers={"Authorization": "Bearer anything"},
        )

    for resp in (no_header, with_header):
        assert resp.status_code == 503
        assert resp.json() == {"detail": "Request failed."}
        assert "anything" not in resp.text

    assert "anything" not in caplog.text


def test_verify_admin_bearer_token_uses_app_state_settings_not_env_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_request_settings prefers request.app.state.settings and never leaks token in errors."""
    monkeypatch.setattr(
        "studyreg.api.dependencies.admin.get_settings",
        lambda: (_ for _ in ()).throw(AssertionError("Should not call get_settings()")),
    )
    app_settings = _make_settings(ADMIN_API_TOKEN="app-scoped-secret-123")
    fake_request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=app_settings))
    )

    resolved = get_request_settings(fake_request)  # type: ignore[arg-type]
    assert resolved is app_settings

    verify_admin_bearer_token("Bearer app-scoped-secret-123", resolved)

    with pytest.raises(HTTPException) as exc_info:
        verify_admin_bearer_token("Bearer bad-candidate-999", resolved)
    assert exc_info.value.status_code == 401
    assert "app-scoped-secret-123" not in str(exc_info.value.detail)
    assert "bad-candidate-999" not in str(exc_info.value.detail)
