"""Unit tests for Alembic migration infrastructure without live PostgreSQL."""

from __future__ import annotations

import importlib.util
from configparser import ConfigParser
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import OperationalError

import studyreg.models
from studyreg.config import Settings
from studyreg.db.base import DEFAULT_APPLICATION_SCHEMA, Base

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = PROJECT_ROOT / "alembic.ini"
ALEMBIC_ENV_PATH = PROJECT_ROOT / "alembic" / "env.py"

APP_PW = "AppSecretTest#11"
MIG_PW = "MigratorSecretTest#22"


def _load_alembic_env_module() -> Any:
    spec = importlib.util.spec_from_file_location("studyreg_alembic_env", ALEMBIC_ENV_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DEBUG=True,
        SECRET_KEY="test-secret-key-for-alembic",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS=APP_PW,
        DATABASE_HOST="localhost",
        DATABASE_PORT=5432,
        DATABASE_DB="studyreg_ai",
        DATABASE_SCHEMA="studyreg",
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS=MIG_PW,
    )


def test_alembic_ini_has_no_hardcoded_credentials_and_loads_script_dir() -> None:
    """alembic.ini leaves sqlalchemy.url empty and points to valid alembic script dir."""
    parser = ConfigParser()
    parser.read(ALEMBIC_INI_PATH, encoding="utf-8")

    assert parser.get("alembic", "script_location") == "alembic"
    assert parser.get("alembic", "sqlalchemy.url").strip() == ""

    alembic_cfg = Config(str(ALEMBIC_INI_PATH))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    assert Path(script_dir.dir).resolve() == (PROJECT_ROOT / "alembic").resolve()
    heads = script_dir.get_heads()
    assert len(heads) == 1
    assert heads[0] == "3c02b2c3d4e5"


def test_migration_engine_uses_migration_role_not_app_or_postgres() -> None:
    """build_migration_engine uses MIGRATION_USER/MIGRATION_PASS and psycopg 3 sync driver."""
    alembic_env = _load_alembic_env_module()
    settings = _make_settings()

    engine = alembic_env.build_migration_engine(settings)
    try:
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.url.username == "studyreg_migrator"
        assert engine.url.username != settings.DATABASE_USER
        assert engine.url.username != "postgres"
        assert engine.url.password == MIG_PW
        assert engine.url.password != APP_PW
        assert engine.url.database == "studyreg_ai"
        assert engine.echo is False
    finally:
        engine.dispose()


def test_schema_and_version_table_configuration() -> None:
    """Alembic targets the studyreg schema for both models and alembic_version."""
    alembic_env = _load_alembic_env_module()
    settings = _make_settings()

    kwargs = alembic_env.get_configure_kwargs(settings)
    assert kwargs["target_metadata"] is Base.metadata
    assert kwargs["version_table_schema"] == "studyreg"
    assert kwargs["include_schemas"] is True
    assert kwargs["compare_type"] is True
    assert kwargs["compare_server_default"] is True

    include_name = kwargs["include_name"]
    assert include_name("studyreg", "schema", {}) is True
    assert include_name("public", "schema", {}) is False
    assert include_name("documents", "table", {"schema_name": "studyreg"}) is True


def test_target_metadata_registers_application_tables() -> None:
    """Base.metadata uses studyreg schema and registers all implemented ORM tables."""
    assert studyreg.models.Base is Base
    assert Base.metadata.schema == DEFAULT_APPLICATION_SCHEMA
    expected_tables = {
        "studyreg.institutions",
        "studyreg.study_programs",
        "studyreg.regulations",
        "studyreg.regulation_cross_references",
        "studyreg.program_regulation_applicability",
        "studyreg.regulation_versions",
        "studyreg.source_documents",
        "studyreg.document_pages",
        "studyreg.sections",
        "studyreg.paragraphs",
        "studyreg.document_tables",
        "studyreg.chunks",
        "studyreg.chunk_elements",
        "studyreg.chunk_embeddings",
        "studyreg.ingestion_jobs",
        "studyreg.ingestion_events",
        "studyreg.upload_intents",
        "studyreg.users",
        "studyreg.local_credentials",
        "studyreg.auth_sessions",
        "studyreg.user_program_memberships",
        "studyreg.security_audit_logs",
        "studyreg.query_logs",
        "studyreg.feedback",
    }
    assert set(Base.metadata.tables.keys()) == expected_tables


def test_offline_mode_redacts_passwords_and_configures_version_table_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline migration mode configures studyreg schema without exposing raw passwords."""
    alembic_env = _load_alembic_env_module()
    settings = _make_settings()

    captured_config: dict[str, Any] = {}
    ran_migrations = False

    class _Tx:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_configure(**kwargs: Any) -> None:
        captured_config.update(kwargs)

    def _fake_run_migrations() -> None:
        nonlocal ran_migrations
        ran_migrations = True

    monkeypatch.setattr(alembic_env.context, "configure", _fake_configure)
    monkeypatch.setattr(alembic_env.context, "begin_transaction", lambda: _Tx())
    monkeypatch.setattr(alembic_env.context, "run_migrations", _fake_run_migrations)

    alembic_env.run_migrations_offline(settings)

    assert ran_migrations is True
    assert captured_config["version_table_schema"] == "studyreg"
    assert MIG_PW not in str(captured_config["url"])
    assert APP_PW not in str(captured_config["url"])
    assert "studyreg_migrator" in str(captured_config["url"])


def test_online_mode_executes_with_mocked_engine_and_redacts_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Online mode runs migrations via mocked connection and scrubs secrets on failure."""
    alembic_env = _load_alembic_env_module()
    settings = _make_settings()

    configured: dict[str, Any] = {}
    disposed = False

    class _FakeConn:
        def __enter__(self) -> _FakeConn:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class _FakeEngine:
        def connect(self) -> _FakeConn:
            return _FakeConn()

        def dispose(self) -> None:
            nonlocal disposed
            disposed = True

    class _Tx:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(alembic_env, "build_migration_engine", lambda _s: _FakeEngine())
    monkeypatch.setattr(
        alembic_env.context,
        "configure",
        lambda **kw: configured.update(kw),
    )
    monkeypatch.setattr(alembic_env.context, "begin_transaction", lambda: _Tx())
    monkeypatch.setattr(alembic_env.context, "run_migrations", lambda: None)

    alembic_env.run_migrations_online(settings)

    assert disposed is True
    assert configured["version_table_schema"] == "studyreg"
    assert configured["target_metadata"] is Base.metadata

    # Verify exception path never leaks MIG_PW even if SQLAlchemy error string includes it.
    class _FailingEngine:
        def connect(self) -> _FakeConn:
            raise OperationalError("SELECT 1", None, Exception(f"password={MIG_PW}"))

        def dispose(self) -> None:
            return None

    monkeypatch.setattr(alembic_env, "build_migration_engine", lambda _s: _FailingEngine())

    with pytest.raises(RuntimeError) as exc_info:
        alembic_env.run_migrations_online(settings)

    assert MIG_PW not in str(exc_info.value)
    assert APP_PW not in str(exc_info.value)
