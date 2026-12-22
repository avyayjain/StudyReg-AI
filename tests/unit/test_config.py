"""Unit tests for standardized Pydantic Settings and safe SQLAlchemy URL generation."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus

import pytest
from pydantic import SecretStr, ValidationError

from studyreg.config import Settings, get_settings

pytestmark = pytest.mark.unit

DEV_APP_PASS = "dev_local_app_pw"
DEV_MIG_PASS = "dev_local_mig_pw"
DEV_SECRET = "dev-local-secret-key"

PROD_APP_PASS = "StrongAppValue#99@/:"
PROD_MIG_PASS = "StrongMigValue#88@/:"
PROD_SECRET = "prod-strong-random-secret-value-2026"


def _base_dev_kwargs(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI",
        "APP_ENV": "development",
        "DEBUG": True,
        "LOG_LEVEL": "INFO",
        "SECRET_KEY": DEV_SECRET,
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": DEV_APP_PASS,
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": DEV_MIG_PASS,
    }
    data.update(overrides)
    return data


def test_valid_development_configuration(tmp_path: Path) -> None:
    """Development mode accepts local debug flags and all standardized settings."""
    settings = Settings(
        **_base_dev_kwargs(
            LOG_LEVEL="debug",
            DATA_DIR=tmp_path / "data",
            DOCUMENT_STORAGE_DIR=tmp_path / "data" / "documents",
            TEMP_STORAGE_DIR=tmp_path / "data" / "temp",
        )
    )

    assert settings.APP_ENV == "development"
    assert settings.DEBUG is True
    assert settings.LOG_LEVEL == "DEBUG"
    assert settings.DATABASE_SCHEMA == "studyreg"
    assert settings.EMBEDDING_DIMENSIONS == 384
    assert settings.BM25_TOP_K == 30
    assert settings.VECTOR_TOP_K == 30
    assert settings.RRF_K == 60
    assert settings.RERANKER_PROVIDER == "local"
    assert settings.RERANKER_MODEL == "BAAI/bge-reranker-v2-m3"
    assert settings.RERANKER_DEVICE == "cpu"
    assert settings.RERANK_CANDIDATE_LIMIT == 25
    assert settings.FINAL_CONTEXT_TOP_K == 6
    assert settings.RERANKER_TIMEOUT_SECONDS == 2.0
    assert settings.RERANKER_BATCH_SIZE == 8
    assert not (tmp_path / "data").exists()


def test_production_mock_reranker_rejected() -> None:
    """Production mode must reject RERANKER_PROVIDER='mock'."""
    with pytest.raises(ValidationError, match="Mock providers must not be configured"):
        Settings(
            **_base_dev_kwargs(
                APP_ENV="production",
                DEBUG=False,
                SECRET_KEY=PROD_SECRET,
                DATABASE_PASS=PROD_APP_PASS,
                MIGRATION_PASS=PROD_MIG_PASS,
                RERANKER_PROVIDER="mock",
            )
        )


@pytest.mark.parametrize("provider", ["local", "disabled"])
def test_production_allowed_reranker_providers(provider: str) -> None:
    """Production mode allows local and disabled reranker providers."""
    settings = Settings(
        **_base_dev_kwargs(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY=PROD_SECRET,
            DATABASE_PASS=PROD_APP_PASS,
            MIGRATION_PASS=PROD_MIG_PASS,
            OIDC_ISSUER_URL="https://idp.studyreg.example",
            OIDC_AUDIENCE="studyreg-api",
            RERANKER_PROVIDER=provider,
        )
    )
    assert settings.RERANKER_PROVIDER == provider


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("RERANK_CANDIDATE_LIMIT", 0),
        ("RERANK_CANDIDATE_LIMIT", 41),
        ("RERANK_CANDIDATE_LIMIT", True),
        ("FINAL_CONTEXT_TOP_K", 0),
        ("FINAL_CONTEXT_TOP_K", 21),
        ("FINAL_CONTEXT_TOP_K", True),
        ("RERANKER_BATCH_SIZE", 0),
        ("RERANKER_BATCH_SIZE", 33),
        ("RERANKER_BATCH_SIZE", True),
        ("RERANKER_TIMEOUT_SECONDS", 0.0),
        ("RERANKER_TIMEOUT_SECONDS", -1.0),
        ("RERANKER_TIMEOUT_SECONDS", float("nan")),
        ("RERANKER_TIMEOUT_SECONDS", True),
    ],
)
def test_invalid_reranker_limits_rejected(field_name: str, bad_value: object) -> None:
    """Reranker limits and timeouts must enforce ADR/design bounds."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(**{field_name: bad_value}))


@pytest.mark.parametrize("bad_rrf_k", [0, -1, 1, 59, 61, 1000, 1001, True, False])
def test_invalid_rrf_k_rejected(bad_rrf_k: int | bool) -> None:
    """RRF_K must equal 60 per ADR 0006 and must not be a boolean."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(RRF_K=bad_rrf_k))


def test_valid_rrf_k_accepted() -> None:
    """RRF_K accepts 60 per ADR 0006."""
    settings = Settings(**_base_dev_kwargs(RRF_K=60))
    assert settings.RRF_K == 60


def test_valid_test_configuration() -> None:
    """Test mode validates cleanly without production-only credential checks."""
    settings = Settings(**_base_dev_kwargs(APP_ENV="test"))
    assert settings.APP_ENV == "test"


@pytest.mark.parametrize("bad_env", ["staging", "local", "prod", ""])
def test_invalid_app_env_rejected(bad_env: str) -> None:
    """Only development, test, and production are permitted for APP_ENV."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(APP_ENV=bad_env))


def test_production_debug_rejected() -> None:
    """Production mode must reject DEBUG=True."""
    with pytest.raises(ValidationError, match="DEBUG must be false"):
        Settings(
            **_base_dev_kwargs(
                APP_ENV="production",
                DEBUG=True,
                SECRET_KEY=PROD_SECRET,
                DATABASE_PASS=PROD_APP_PASS,
                MIGRATION_PASS=PROD_MIG_PASS,
            )
        )


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("DATABASE_PASS", "ENTER_APP_PASSWORD"),
        ("DATABASE_PASS", "CHANGE_ME"),
        ("MIGRATION_PASS", "ENTER_MIGRATOR_PASSWORD"),
        ("SECRET_KEY", "REPLACE_WITH_SECURE_RANDOM_SECRET"),
        ("SECRET_KEY", "GENERATE_A_SECURE_SECRET"),
        ("SECRET_KEY", "short"),
    ],
)
def test_production_placeholder_secrets_rejected(field_name: str, bad_value: str) -> None:
    """Production mode rejects placeholder or weak passwords and secret keys."""
    kwargs = _base_dev_kwargs(
        APP_ENV="production",
        DEBUG=False,
        SECRET_KEY=PROD_SECRET,
        DATABASE_PASS=PROD_APP_PASS,
        MIGRATION_PASS=PROD_MIG_PASS,
    )
    kwargs[field_name] = bad_value

    with pytest.raises(ValidationError) as exc_info:
        Settings(**kwargs)

    assert bad_value not in str(exc_info.value)


@pytest.mark.parametrize("user_field", ["DATABASE_USER", "MIGRATION_USER"])
def test_postgres_superuser_rejected(user_field: str) -> None:
    """The PostgreSQL 'postgres' superuser must never be used for app or migration config."""
    with pytest.raises(ValidationError, match="postgres"):
        Settings(**_base_dev_kwargs(**{user_field: "postgres"}))


@pytest.mark.parametrize("bad_schema", ["studyreg; DROP SCHEMA public;", "1bad", "a-b", ""])
def test_invalid_database_schema_rejected(bad_schema: str) -> None:
    """DATABASE_SCHEMA must be a safe PostgreSQL identifier."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(DATABASE_SCHEMA=bad_schema))


@pytest.mark.parametrize("field_name", ["EMBEDDING_DIMENSIONS", "MAX_WORKERS", "CPU_THREAD_LIMIT"])
@pytest.mark.parametrize("bad_value", [0, -1, -100])
def test_positive_integer_validation(field_name: str, bad_value: int) -> None:
    """Numeric capacity and dimension settings must be strictly positive integers."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(**{field_name: bad_value}))


@pytest.mark.parametrize("bad_port", [0, -1, 65536])
def test_database_port_bounds(bad_port: int) -> None:
    """DATABASE_PORT must be within TCP port bounds 1..65535."""
    with pytest.raises(ValidationError):
        Settings(**_base_dev_kwargs(DATABASE_PORT=bad_port))


@pytest.mark.parametrize("bad_level", ["TRACE", "VERBOSE", "INVALID", ""])
def test_invalid_log_level_rejected(bad_level: str) -> None:
    """LOG_LEVEL must match standard Python logging level names."""
    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings(**_base_dev_kwargs(LOG_LEVEL=bad_level))


def test_url_generation_handles_special_characters_and_separates_roles() -> None:
    """URL.create safely encodes special chars and keeps app vs migration URLs separate."""
    app_pw = "p@ss/w:ord#1%"
    mig_pw = "m!g/p:w#2@"
    settings = Settings(
        **_base_dev_kwargs(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY=PROD_SECRET,
            DATABASE_PASS=app_pw,
            MIGRATION_PASS=mig_pw,
            OIDC_ISSUER_URL="https://idp.example.org",
            OIDC_AUDIENCE="studyreg-api",
        )
    )

    assert isinstance(settings.database_url, SecretStr)
    assert isinstance(settings.migration_url, SecretStr)

    app_url = settings.get_database_url()
    mig_url = settings.get_migration_url()

    assert app_url.startswith("postgresql+psycopg://studyreg_app:")
    assert quote_plus(app_pw) in app_url
    assert app_url.endswith("@localhost:5432/studyreg_ai")

    assert mig_url.startswith("postgresql+psycopg://studyreg_migrator:")
    assert quote_plus(mig_pw) in mig_url
    assert mig_url != app_url


def test_environment_variable_overrides_dotenv_and_ignores_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Environment variables override .env values and unknown keys (e.g. admin pass) are ignored."""
    env_file = tmp_path / ".env.test"
    env_file.write_text(
        "\n".join(
            [
                'APP_NAME="FromEnvFile"',
                'APP_ENV="development"',
                'DEBUG="True"',
                'LOG_LEVEL="INFO"',
                f'SECRET_KEY="{DEV_SECRET}"',
                'DATABASE_USER="studyreg_app"',
                f'DATABASE_PASS="{DEV_APP_PASS}"',
                'DATABASE_HOST="localhost"',
                'DATABASE_PORT="5432"',
                'DATABASE_DB="studyreg_ai"',
                'DATABASE_SCHEMA="studyreg"',
                'MIGRATION_USER="studyreg_migrator"',
                f'MIGRATION_PASS="{DEV_MIG_PASS}"',
                'DATABASE_ADMIN_PASS="should_be_ignored"',
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("APP_NAME", "OverriddenByEnvVar")
    monkeypatch.setenv("MAX_WORKERS", "6")
    monkeypatch.setenv("UNKNOWN_EXTRA_VAR", "ignored_value")

    settings = Settings(_env_file=env_file)

    assert settings.APP_NAME == "OverriddenByEnvVar"
    assert settings.MAX_WORKERS == 6
    assert not hasattr(settings, "DATABASE_ADMIN_PASS")
    assert not hasattr(settings, "UNKNOWN_EXTRA_VAR")


def test_secret_redaction_in_all_representations() -> None:
    """Passwords and SECRET_KEY must never leak in repr, str, JSON, URL objects, or masked URL."""
    app_pw = "UltraSecretAppToken_98765"
    mig_pw = "UltraSecretMigToken_54321"
    sec_key = "UltraSecretAppKey_11223344"

    settings = Settings(
        **_base_dev_kwargs(
            DATABASE_PASS=app_pw,
            MIGRATION_PASS=mig_pw,
            SECRET_KEY=sec_key,
        )
    )

    for forbidden in (app_pw, mig_pw, sec_key):
        assert forbidden not in repr(settings)
        assert forbidden not in str(settings)
        assert forbidden not in settings.model_dump_json()
        assert forbidden not in str(settings.model_dump())
        assert forbidden not in repr(settings.database_url)
        assert forbidden not in repr(settings.migration_url)
        assert forbidden not in str(settings.get_sqlalchemy_url(for_migration=False))
        assert forbidden not in str(settings.get_sqlalchemy_url(for_migration=True))
        assert forbidden not in settings.masked_database_url()

    assert "studyreg_app" not in settings.masked_database_url()


def test_get_settings_returns_cached_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_settings() caches the Settings instance until cache_clear() is called."""
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SECRET_KEY", DEV_SECRET)
    monkeypatch.setenv("DATABASE_USER", "studyreg_app")
    monkeypatch.setenv("DATABASE_PASS", DEV_APP_PASS)
    monkeypatch.setenv("MIGRATION_USER", "studyreg_migrator")
    monkeypatch.setenv("MIGRATION_PASS", DEV_MIG_PASS)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    get_settings.cache_clear()
    try:
        first = get_settings()
        second = get_settings()
        assert first is second
    finally:
        get_settings.cache_clear()
