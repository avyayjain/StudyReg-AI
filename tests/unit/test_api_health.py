"""Unit tests for the FastAPI application factory, lifespan, and health endpoints."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from studyreg.config import Settings
from studyreg.db import DatabaseHealthReport, DatabaseHealthStatus, dispose_engine, get_engine

pytestmark = pytest.mark.unit

APP_PW = "RuntimeSecretForApi#99"
MIG_PW = "MigrationSecretForApi#88"


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI Test",
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "api-unit-test-secret-key",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": APP_PW,
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": MIG_PW,
    }
    data.update(overrides)
    return Settings(**data)


def test_importing_api_modules_does_not_create_engine_or_connect() -> None:
    """Importing main/api/health modules never initializes a DB engine or connection."""
    dispose_engine()
    assert get_engine.cache_info().currsize == 0

    import studyreg.api
    import studyreg.api.main
    import studyreg.api.routes.health
    import studyreg.main

    importlib.reload(studyreg.api.routes.health)
    importlib.reload(studyreg.api.main)
    importlib.reload(studyreg.api)
    importlib.reload(studyreg.main)

    assert get_engine.cache_info().currsize == 0


def test_create_app_metadata_and_production_docs_disabled() -> None:
    """create_app configures FastAPI metadata from Settings and disables debug tracebacks."""
    from studyreg.api import create_app

    dev_app = create_app(_make_settings(APP_ENV="development", DEBUG=True))
    assert isinstance(dev_app, FastAPI)
    assert dev_app.title == "StudyReg AI Test"
    assert dev_app.debug is False
    assert dev_app.docs_url == "/docs"

    prod_app = create_app(
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-api-secret-key-2026",
            OIDC_ISSUER_URL="https://idp.example.org",
            OIDC_AUDIENCE="studyreg-api",
        )
    )
    assert prod_app.debug is False
    assert prod_app.docs_url is None
    assert prod_app.redoc_url is None
    assert prod_app.openapi_url is None


def test_lifespan_initializes_runtime_engine_and_disposes_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup initializes runtime engine lazily and shutdown disposes it cleanly."""
    from studyreg.api import main as api_main

    events: list[str] = []

    class _FakeEngine:
        def dispose(self) -> None:
            events.append("disposed")

    fake_engine = _FakeEngine()

    def _fake_create_engine(cfg: Settings) -> _FakeEngine:
        events.append(f"created:{cfg.DATABASE_USER}")
        return fake_engine

    monkeypatch.setattr(api_main, "create_db_engine", _fake_create_engine)
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: "fake_factory")

    settings = _make_settings()
    app = api_main.create_app(settings)
    assert events == []

    with TestClient(app) as client:
        assert events == ["created:studyreg_app"]
        assert app.state.db_engine is fake_engine
        assert app.state.session_factory == "fake_factory"
        resp = client.get("/health/live")
        assert resp.status_code == 200

    assert events == ["created:studyreg_app", "disposed"]


def test_default_settings_lifespan_calls_dispose_engine_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default-settings lifespan uses get_engine() and invokes dispose_engine() on shutdown."""
    from studyreg.api import main as api_main

    events: list[str] = []

    class _FakeEngine:
        def dispose(self) -> None:
            events.append("engine_dispose")

    monkeypatch.setattr(api_main, "get_settings", lambda: _make_settings())
    monkeypatch.setattr(
        api_main, "get_engine", lambda: events.append("get_engine") or _FakeEngine()
    )
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: "fake_factory")
    monkeypatch.setattr(api_main, "dispose_engine", lambda: events.append("dispose_engine"))

    app = api_main.create_app()
    assert events == []

    with TestClient(app):
        assert events == ["get_engine"]

    assert events == ["get_engine", "engine_dispose", "dispose_engine"]


def test_liveness_endpoint_requires_no_database_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /health/live responds HTTP 200 without invoking DB checks or opening connections."""
    from studyreg.api import main as api_main
    from studyreg.api.routes import health as health_routes

    class _NoConnectEngine:
        def connect(self) -> None:
            raise AssertionError("Database connect() must not be called for /health/live")

        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _NoConnectEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: None)
    monkeypatch.setattr(
        health_routes,
        "check_database_health",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("check_database_health must not be called for /health/live")
        ),
    )

    app = api_main.create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "app_name": "StudyReg AI Test",
        "environment": "test",
    }


def test_readiness_endpoint_healthy_returns_200_and_public_dict_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /health/ready returns HTTP 200 and omits internal diagnostics when healthy."""
    from studyreg.api import main as api_main
    from studyreg.api.routes import health as health_routes

    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: None)

    report = DatabaseHealthReport(
        status=DatabaseHealthStatus.HEALTHY,
        database="studyreg_ai",
        schema="studyreg",
        vector_extension_version="1.0.0",
        embedding_dimension=384,
        diagnostic="internal note that must stay private",
    )
    monkeypatch.setattr(health_routes, "check_database_health", lambda **kwargs: report)

    app = api_main.create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body == report.to_public_dict()
    assert "diagnostic" not in body
    assert APP_PW not in response.text
    assert MIG_PW not in response.text


@pytest.mark.parametrize(
    "status_val,error_code,diagnostic",
    [
        (
            DatabaseHealthStatus.UNHEALTHY,
            "DB_CONNECTION_ERROR",
            f"OperationalError: postgresql+psycopg://studyreg_app:{APP_PW}@localhost/studyreg_ai",
        ),
        (
            DatabaseHealthStatus.MISMATCH,
            "SCHEMA_MISMATCH",
            "Expected schema 'studyreg', got 'public'.",
        ),
    ],
)
def test_readiness_endpoint_unhealthy_or_mismatch_returns_503_without_diagnostics(
    status_val: DatabaseHealthStatus,
    error_code: str,
    diagnostic: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /health/ready returns HTTP 503 for UNHEALTHY/MISMATCH with no diagnostic field."""
    from studyreg.api import main as api_main
    from studyreg.api.routes import health as health_routes

    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: None)

    report = DatabaseHealthReport(
        status=status_val,
        database="studyreg_ai",
        schema="studyreg",
        error_code=error_code,
        diagnostic=diagnostic,
    )
    monkeypatch.setattr(health_routes, "check_database_health", lambda **kwargs: report)

    app = api_main.create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body == report.to_public_dict()
    assert "diagnostic" not in body
    assert body["error_code"] == error_code
    assert APP_PW not in response.text
    assert MIG_PW not in response.text


def test_error_handlers_return_predictable_json_without_stack_traces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unhandled exceptions and HTTP errors return clean JSON without leaking internals."""
    from studyreg.api import main as api_main

    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: None)

    app = api_main.create_app(_make_settings())

    @app.get("/_test_boom")
    def _boom() -> dict[str, Any]:
        raise RuntimeError(f"raw SQL leak SELECT * FROM studyreg WHERE pw={APP_PW}")

    with TestClient(app, raise_server_exceptions=False) as client:
        not_found = client.get("/does-not-exist")
        assert not_found.status_code == 404
        assert not_found.json() == {"detail": "Not Found"}

        method_not_allowed = client.post("/health/live")
        assert method_not_allowed.status_code == 405
        assert method_not_allowed.json() == {"detail": "Method Not Allowed"}
        assert "allow" in method_not_allowed.headers

        boom_resp = client.get("/_test_boom")
        assert boom_resp.status_code == 500
        assert boom_resp.json() == {"detail": "Internal server error."}
        assert APP_PW not in boom_resp.text
        assert "Traceback" not in boom_resp.text
        assert "SELECT" not in boom_resp.text


def test_http_exception_never_leaks_sensitive_details_and_preserves_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTPException hides arbitrary detail text (passwords/URLs/SQL) and keeps headers."""
    from studyreg.api import main as api_main

    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda eng: None)

    app = api_main.create_app(_make_settings())
    leaked_url = f"postgresql+psycopg://studyreg_app:{APP_PW}@localhost:5432/studyreg_ai"
    leaked_sql = "SELECT * FROM studyreg.regulations"

    @app.get("/_test_leaky_400")
    def _leaky_400() -> dict[str, Any]:
        raise HTTPException(
            status_code=400,
            detail=f"Failure connecting to {leaked_url} running {leaked_sql}",
            headers={"X-Correlation-Id": "req-123"},
        )

    @app.get("/_test_leaky_404")
    def _leaky_404() -> dict[str, Any]:
        raise HTTPException(
            status_code=404,
            detail=f"Missing row with password {APP_PW}",
        )

    with TestClient(app, raise_server_exceptions=False) as client:
        resp_400 = client.get("/_test_leaky_400")
        assert resp_400.status_code == 400
        assert resp_400.json() == {"detail": "Request failed."}
        assert resp_400.headers.get("X-Correlation-Id") == "req-123"
        for sensitive in (APP_PW, "postgresql+psycopg://", leaked_sql):
            assert sensitive not in resp_400.text

        resp_404 = client.get("/_test_leaky_404")
        assert resp_404.status_code == 404
        assert resp_404.json() == {"detail": "Not Found"}
        assert APP_PW not in resp_404.text
