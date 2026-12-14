"""Unit tests for SQLAlchemy database engine, session lifecycle, and health checks."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

import studyreg.db
from studyreg.config import Settings
from studyreg.db import (
    DatabaseHealthStatus,
    check_database_health,
    create_db_engine,
    create_session_factory,
    db_session,
    dispose_engine,
    get_db_session,
    get_engine,
    get_session_factory,
)

pytestmark = pytest.mark.unit

APP_PW = "RuntimeAppSecret#42"
MIG_PW = "MigratorSecret#99"


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "unit-test-secret-key",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": APP_PW,
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": MIG_PW,
        "EMBEDDING_DIMENSIONS": 384,
        "DB_POOL_SIZE": 4,
        "DB_MAX_OVERFLOW": 2,
        "DB_POOL_TIMEOUT": 15,
        "DB_POOL_RECYCLE": 900,
    }
    data.update(overrides)
    return Settings(**data)


def test_pool_settings_validation() -> None:
    """Database pool settings enforce lower bounds, upper bounds, and <= 10 total connections."""
    default_settings = Settings(
        _env_file=None,
        APP_ENV="test",
        SECRET_KEY="unit-test-secret-key",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS=APP_PW,
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS=MIG_PW,
    )
    assert default_settings.DB_POOL_SIZE == 5
    assert default_settings.DB_MAX_OVERFLOW == 5
    assert default_settings.DB_POOL_TIMEOUT == 30
    assert default_settings.DB_POOL_RECYCLE == 1800

    settings = _make_settings()
    assert settings.DB_POOL_SIZE == 4
    assert settings.DB_MAX_OVERFLOW == 2
    assert settings.DB_POOL_TIMEOUT == 15
    assert settings.DB_POOL_RECYCLE == 900

    # Lower bounds
    with pytest.raises(ValidationError):
        _make_settings(DB_POOL_SIZE=0)
    with pytest.raises(ValidationError):
        _make_settings(DB_MAX_OVERFLOW=-1)
    with pytest.raises(ValidationError):
        _make_settings(DB_POOL_TIMEOUT=0)
    with pytest.raises(ValidationError):
        _make_settings(DB_POOL_RECYCLE=0)

    # Upper bounds and total pool cap
    with pytest.raises(ValidationError):
        _make_settings(DB_POOL_SIZE=11, DB_MAX_OVERFLOW=0)
    with pytest.raises(ValidationError):
        _make_settings(DB_POOL_SIZE=1, DB_MAX_OVERFLOW=11)
    with pytest.raises(ValidationError, match="must not exceed 10"):
        _make_settings(DB_POOL_SIZE=6, DB_MAX_OVERFLOW=5)

    max_allowed = _make_settings(DB_POOL_SIZE=5, DB_MAX_OVERFLOW=5)
    assert max_allowed.DB_POOL_SIZE + max_allowed.DB_MAX_OVERFLOW == 10


def test_create_db_engine_uses_runtime_role_and_safe_defaults() -> None:
    """Engine factory uses runtime app credentials, pool_pre_ping, and disables SQL echo."""
    dispose_engine()
    assert studyreg.db.get_engine.cache_info().currsize == 0

    settings = _make_settings()
    engine = create_db_engine(settings)
    try:
        assert engine.url.username == "studyreg_app"
        assert engine.url.username != settings.MIGRATION_USER
        assert engine.url.username != "postgres"
        assert engine.url.password == APP_PW
        assert engine.url.password != MIG_PW
        assert engine.echo is False
        assert engine.hide_parameters is True
        assert engine.pool._pre_ping is True
        assert engine.pool.size() == 4
        assert engine.pool._max_overflow == 2
        assert engine.pool._timeout == 15
        assert engine.pool._recycle == 900
    finally:
        engine.dispose()

    # dispose_engine must not lazily create an engine when cache is empty
    dispose_engine()
    assert get_engine.cache_info().currsize == 0


def test_session_factory_configuration_and_explicit_transactions() -> None:
    """Session factory disables autoflush/expire_on_commit and never silently commits."""
    settings = _make_settings()
    engine = create_db_engine(settings)
    try:
        factory = create_session_factory(engine)
        assert factory.kw["autoflush"] is False
        assert factory.kw["expire_on_commit"] is False
    finally:
        engine.dispose()


def test_db_session_closes_without_implicit_commit_and_rolls_back_on_error() -> None:
    """db_session and get_db_session roll back on failure and always close sessions."""
    events: list[str] = []

    class _FakeSession:
        def commit(self) -> None:
            events.append("commit")

        def rollback(self) -> None:
            events.append("rollback")

        def close(self) -> None:
            events.append("close")

    def _fake_factory() -> _FakeSession:
        events.append("open")
        return _FakeSession()

    # Normal exit: opens and closes without calling commit()
    with db_session(_fake_factory) as sess:  # type: ignore[arg-type]
        assert isinstance(sess, _FakeSession)
    assert events == ["open", "close"]

    # Error exit: rolls back and closes, then re-raises
    events.clear()
    with pytest.raises(RuntimeError, match="boom"):
        with db_session(_fake_factory):  # type: ignore[arg-type]
            raise RuntimeError("boom")
    assert events == ["open", "rollback", "close"]


def test_get_db_session_generator_delegates_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """FastAPI get_db_session dependency yields and closes without silent commit."""
    events: list[str] = []

    class _FakeSession:
        def rollback(self) -> None:
            events.append("rollback")

        def close(self) -> None:
            events.append("close")

    get_session_factory.cache_clear()
    monkeypatch.setattr(
        "studyreg.db.session.get_session_factory",
        lambda: lambda: _FakeSession(),
    )
    gen = get_db_session()
    sess = next(gen)
    assert isinstance(sess, _FakeSession)
    with pytest.raises(StopIteration):
        next(gen)
    assert events == ["close"]


class _FakeResult:
    def __init__(self, scalar: Any = None, one: Any = None) -> None:
        self._scalar = scalar
        self._one = one

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def one(self) -> Any:
        return self._one


class _FakeConn:
    def __init__(self, responses: list[_FakeResult]) -> None:
        self._responses = list(responses)
        self.rolled_back = False

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, stmt: Any, params: Any = None) -> _FakeResult:
        return self._responses.pop(0)

    def rollback(self) -> None:
        self.rolled_back = True


class _FakeEngine:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def connect(self) -> _FakeConn:
        return self._conn


def test_health_check_healthy_report_and_public_dict() -> None:
    """Health check reports HEALTHY when DB, schema, pgvector, and vector(384) match."""
    settings = _make_settings()
    conn = _FakeConn(
        [
            _FakeResult(scalar=1),
            _FakeResult(one=("studyreg_ai", "studyreg")),
            _FakeResult(scalar="1.0.0"),
            _FakeResult(scalar="vector(384)"),
        ]
    )
    report = check_database_health(engine=_FakeEngine(conn), settings=settings)  # type: ignore[arg-type]

    assert conn.rolled_back is True
    assert report.status is DatabaseHealthStatus.HEALTHY
    assert report.database == "studyreg_ai"
    assert report.schema == "studyreg"
    assert report.vector_extension_version == "1.0.0"
    assert report.embedding_dimension == 384
    assert report.error_code is None

    public = report.to_public_dict()
    assert public == {
        "status": "healthy",
        "database": "studyreg_ai",
        "schema": "studyreg",
        "vector_extension_version": "1.0.0",
        "embedding_dimension": 384,
        "error_code": None,
    }
    assert "diagnostic" not in public


@pytest.mark.parametrize(
    "responses,expected_code",
    [
        (
            [_FakeResult(scalar=1), _FakeResult(one=("wrong_db", "studyreg"))],
            "DATABASE_MISMATCH",
        ),
        (
            [_FakeResult(scalar=1), _FakeResult(one=("studyreg_ai", "public"))],
            "SCHEMA_MISMATCH",
        ),
        (
            [
                _FakeResult(scalar=1),
                _FakeResult(one=("studyreg_ai", "studyreg")),
                _FakeResult(scalar=None),
            ],
            "VECTOR_EXTENSION_MISSING",
        ),
        (
            [
                _FakeResult(scalar=1),
                _FakeResult(one=("studyreg_ai", "studyreg")),
                _FakeResult(scalar="1.0.0"),
                _FakeResult(scalar="vector(768)"),
            ],
            "EMBEDDING_DIMENSION_MISMATCH",
        ),
    ],
)
def test_health_check_detects_configuration_and_schema_mismatches(
    responses: list[_FakeResult],
    expected_code: str,
) -> None:
    """Health check classifies database, schema, extension, and vector mismatches."""
    settings = _make_settings()
    conn = _FakeConn(responses)
    report = check_database_health(engine=_FakeEngine(conn), settings=settings)  # type: ignore[arg-type]

    assert conn.rolled_back is True
    assert report.status is DatabaseHealthStatus.MISMATCH
    assert report.error_code == expected_code


def test_health_check_unhealthy_sanitizes_database_errors() -> None:
    """Connection failures yield UNHEALTHY and scrub URLs/paths from internal diagnostics."""
    settings = _make_settings()

    class _Diag:
        message_primary = f"connection to postgresql+psycopg://u:{APP_PW}@host/db failed"

    class _OrigError(Exception):
        diag = _Diag()

    class _FailingEngine:
        def connect(self) -> None:
            raise OperationalError("SELECT 1", None, _OrigError("raw fail"))

    report = check_database_health(engine=_FailingEngine(), settings=settings)  # type: ignore[arg-type]

    assert report.status is DatabaseHealthStatus.UNHEALTHY
    assert report.error_code == "DB_CONNECTION_ERROR"
    assert report.diagnostic is not None
    assert APP_PW not in report.diagnostic
    assert "OperationalError" in report.diagnostic
    assert APP_PW not in str(report.to_public_dict())
