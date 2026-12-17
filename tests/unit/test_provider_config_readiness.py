"""Unit tests for Phase 0 Task 8D provider configuration, timeouts, and factory readiness."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from pydantic import ValidationError

from studyreg.config import Settings
from studyreg.providers import (
    LocalEmbeddingProvider,
    MockEmbeddingProvider,
    MockLLMClient,
    ProviderConfigurationError,
    create_embedding_provider,
    create_llm_client,
)

pytestmark = pytest.mark.unit


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "test",
        "SECRET_KEY": "provider-readiness-unit-secret",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "TestAppPass#123",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "TestMigPass#123",
        "EMBEDDING_PROVIDER": "mock",
        "EMBEDDING_MODEL": "intfloat/multilingual-e5-small",
        "EMBEDDING_DIMENSIONS": 384,
        "EMBEDDING_TIMEOUT_SECONDS": 30.0,
        "LLM_PROVIDER": "mock",
        "LLM_MODEL": "mock-cpu-llm",
        "LLM_TIMEOUT_SECONDS": 30.0,
    }
    data.update(overrides)
    return Settings(**data)


@pytest.mark.parametrize("timeout_value", [0.1, 15.0, 30.0, 300.0])
def test_valid_provider_timeout_settings_accepted(timeout_value: float) -> None:
    """Positive finite timeouts within (0, 300] seconds are accepted."""
    cfg = _make_settings(
        EMBEDDING_TIMEOUT_SECONDS=timeout_value,
        LLM_TIMEOUT_SECONDS=timeout_value,
    )
    assert cfg.EMBEDDING_TIMEOUT_SECONDS == timeout_value
    assert cfg.LLM_TIMEOUT_SECONDS == timeout_value


@pytest.mark.parametrize(
    "bad_timeout",
    [0.0, -5.0, 300.1, float("nan"), float("inf"), float("-inf"), True],
)
def test_invalid_provider_timeout_settings_rejected(bad_timeout: object) -> None:
    """Non-positive, non-finite, boolean, or oversized timeouts fail Settings validation."""
    with pytest.raises(ValidationError):
        _make_settings(EMBEDDING_TIMEOUT_SECONDS=bad_timeout)
    with pytest.raises(ValidationError):
        _make_settings(LLM_TIMEOUT_SECONDS=bad_timeout)


@pytest.mark.parametrize("bad_timeout", [0.0, -1.0, 301.0, float("nan"), float("inf"), True])
def test_factories_reject_invalid_timeouts_on_constructed_settings(bad_timeout: object) -> None:
    """Factories defensively validate timeouts even when Settings validation was bypassed."""
    bad_emb = Settings.model_construct(
        **_make_settings().model_dump(),
    )
    object.__setattr__(bad_emb, "EMBEDDING_TIMEOUT_SECONDS", bad_timeout)
    with pytest.raises(ProviderConfigurationError, match="EMBEDDING_TIMEOUT_SECONDS"):
        create_embedding_provider(bad_emb)

    bad_llm = Settings.model_construct(
        **_make_settings().model_dump(),
    )
    object.__setattr__(bad_llm, "LLM_TIMEOUT_SECONDS", bad_timeout)
    with pytest.raises(ProviderConfigurationError, match="LLM_TIMEOUT_SECONDS"):
        create_llm_client(bad_llm)


@pytest.mark.parametrize("provider", ["local", "eu_api"])
@pytest.mark.parametrize("wrong_dim", [128, 256, 768, 1024])
def test_embedding_dimension_mismatch_rejected_for_schema_bound_providers(
    provider: str,
    wrong_dim: int,
) -> None:
    """Non-mock embedding providers must match Vector(384) database schema."""
    with pytest.raises(ValidationError, match="Vector\\(384\\)"):
        _make_settings(EMBEDDING_PROVIDER=provider, EMBEDDING_DIMENSIONS=wrong_dim)

    bypassed = Settings.model_construct(**_make_settings().model_dump())
    object.__setattr__(bypassed, "EMBEDDING_PROVIDER", provider)
    object.__setattr__(bypassed, "EMBEDDING_DIMENSIONS", wrong_dim)
    with pytest.raises(ProviderConfigurationError, match="Embedding dimension mismatch") as exc:
        create_embedding_provider(bypassed)
    assert exc.value.error_code == "EMBEDDING_DIMENSION_MISMATCH"


def test_missing_provider_and_model_configuration_fail_explicitly() -> None:
    """Blank or missing provider and model values fail in Settings and factories."""
    for field in ("EMBEDDING_PROVIDER", "EMBEDDING_MODEL", "LLM_PROVIDER", "LLM_MODEL"):
        with pytest.raises(ValidationError):
            _make_settings(**{field: "   "})

    base_dump = _make_settings().model_dump()

    for field, fn in (
        ("EMBEDDING_PROVIDER", create_embedding_provider),
        ("EMBEDDING_MODEL", create_embedding_provider),
        ("LLM_PROVIDER", create_llm_client),
        ("LLM_MODEL", create_llm_client),
    ):
        broken = Settings.model_construct(**base_dump)
        object.__setattr__(broken, field, "  ")
        with pytest.raises(ProviderConfigurationError) as exc_info:
            fn(broken)
        assert exc_info.value.error_code == "MISSING_PROVIDER_CONFIGURATION"


@pytest.mark.parametrize("bad_provider", ["openai", "anthropic", "ollama", "vllm"])
def test_unsupported_provider_selection_fails_explicitly(bad_provider: str) -> None:
    """Unknown provider identifiers fail in Settings and factories without fallback."""
    with pytest.raises(ValidationError):
        _make_settings(EMBEDDING_PROVIDER=bad_provider)
    with pytest.raises(ValidationError):
        _make_settings(LLM_PROVIDER=bad_provider)

    base_dump = _make_settings().model_dump()
    bad_emb = Settings.model_construct(**base_dump)
    object.__setattr__(bad_emb, "EMBEDDING_PROVIDER", bad_provider)
    with pytest.raises(ProviderConfigurationError) as emb_exc:
        create_embedding_provider(bad_emb)
    assert emb_exc.value.error_code == "UNSUPPORTED_PROVIDER"

    bad_llm = Settings.model_construct(**base_dump)
    object.__setattr__(bad_llm, "LLM_PROVIDER", bad_provider)
    with pytest.raises(ProviderConfigurationError) as llm_exc:
        create_llm_client(bad_llm)
    assert llm_exc.value.error_code == "UNSUPPORTED_PROVIDER"


def test_no_silent_fallback_and_production_rejects_mock_providers() -> None:
    """Unimplemented real providers fail explicitly and production forbids mock providers."""
    local_cfg = _make_settings(EMBEDDING_PROVIDER="local", EMBEDDING_DIMENSIONS=384)
    assert isinstance(create_embedding_provider(local_cfg), LocalEmbeddingProvider)

    for unimplemented in ("eu_api",):
        emb_cfg = _make_settings(EMBEDDING_PROVIDER=unimplemented, EMBEDDING_DIMENSIONS=384)
        with pytest.raises(ProviderConfigurationError, match="no silent fallback") as emb_exc:
            create_embedding_provider(emb_cfg)
        assert emb_exc.value.error_code == "PROVIDER_NOT_IMPLEMENTED"

        llm_cfg = _make_settings(LLM_PROVIDER=unimplemented)
        with pytest.raises(ProviderConfigurationError, match="no silent fallback") as llm_exc:
            create_llm_client(llm_cfg)
        assert llm_exc.value.error_code == "PROVIDER_NOT_IMPLEMENTED"

    with pytest.raises(ValidationError, match="Mock providers must not be configured"):
        _make_settings(
            APP_ENV="production",
            DEBUG=False,
            SECRET_KEY="prod-strong-random-secret-key-2026",
            EMBEDDING_PROVIDER="mock",
            LLM_PROVIDER="local",
        )

    prod_mock = Settings.model_construct(**_make_settings().model_dump())
    object.__setattr__(prod_mock, "APP_ENV", "production")
    with pytest.raises(ProviderConfigurationError) as emb_prod_exc:
        create_embedding_provider(prod_mock)
    assert emb_prod_exc.value.error_code == "MOCK_FORBIDDEN_IN_PRODUCTION"
    with pytest.raises(ProviderConfigurationError) as llm_prod_exc:
        create_llm_client(prod_mock)
    assert llm_prod_exc.value.error_code == "MOCK_FORBIDDEN_IN_PRODUCTION"


def test_mock_factories_and_optional_revision_and_endpoint_validation() -> None:
    """Mock factories stay offline/stateless and optional endpoint/revision rules hold."""
    cfg = _make_settings(
        EMBEDDING_MODEL_REVISION="  ",
        LLM_MODEL_REVISION="v1.0-cpu",
        EU_API_BASE_URL="https://eu.api.example.org/v1",
    )
    assert cfg.EMBEDDING_MODEL_REVISION is None
    assert cfg.LLM_MODEL_REVISION == "v1.0-cpu"
    assert cfg.EU_API_BASE_URL == "https://eu.api.example.org/v1"

    for valid_url in (
        "https://eu.api.example.org/v1",
        "https://eu.api.example.org:8443/v1",
        "https://192.0.2.10/v1",
        "https://[2001:db8::1]:8443/v1",
    ):
        cfg_valid = _make_settings(EU_API_BASE_URL=valid_url)
        assert cfg_valid.EU_API_BASE_URL == valid_url

    emb_a = create_embedding_provider(cfg)
    emb_b = create_embedding_provider(cfg)
    assert isinstance(emb_a, MockEmbeddingProvider)
    assert emb_a is not emb_b
    assert (
        emb_a.embed_query("Prüfungsordnung").vector == emb_b.embed_query("Prüfungsordnung").vector
    )

    llm_a = create_llm_client(cfg)
    llm_b = create_llm_client(cfg)
    assert isinstance(llm_a, MockLLMClient)
    assert llm_a is not llm_b


@pytest.mark.parametrize(
    "bad_url,sensitive_token",
    [
        ("http://eu.api.example.org/v1", "http://eu.api.example.org/v1"),
        ("https:///v1", "https:///v1"),
        ("https://:8443/v1", "https://:8443/v1"),
        ("https://eu api.example.org/v1", "eu api.example.org"),
        ("https://eu.api\t.example.org/v1", "example.org"),
        ("https://eu.api\x00.example.org/v1", "example.org"),
        ("https://eu.api.example.org:abc/v1", ":abc"),
        ("https://eu.api.example.org:/v1", "example.org:/v1"),
        ("https://eu.api.example.org:0/v1", ":0/v1"),
        ("https://eu.api.example.org:65536/v1", ":65536"),
        ("https://eu.api.example.org:99999/v1", ":99999"),
        ("https://user:TopSecretPass99@eu.api.example.org/v1", "TopSecretPass99"),
        ("https://user@eu.api.example.org/v1", "user@"),
        ("https://eu.api.example.org/v1?api_key=SecretKey123", "SecretKey123"),
        ("https://eu.api.example.org/v1?", "example.org/v1?"),
        ("https://eu.api.example.org/v1#SecretFrag", "SecretFrag"),
        ("https://eu.api.example.org/v1#", "example.org/v1#"),
        ("https://eu_api.example.org/v1", "eu_api"),
        ("https://-eu.example.org/v1", "-eu"),
        ("https://eu-.example.org/v1", "eu-."),
        ("https://eu..example.org/v1", "eu..example.org"),
        ("https://.eu.example.org/v1", ".eu.example.org"),
        ("https://eu.example.org./v1", "example.org./v1"),
        (f"https://{'a' * 64}.example.org/v1", "a" * 64),
        ("https://999.0.2.10/v1", "999.0.2.10"),
        ("https://192.0.2.999/v1", "192.0.2.999"),
        ("https://192.0.2/v1", "192.0.2"),
        ("https://0192.0.2.10/v1", "0192.0.2.10"),
        ("https://[2001:db8:::1]:8443/v1", "2001:db8:::1"),
        ("https://[not-ipv6]/v1", "not-ipv6"),
        ("https://[2001:db8::1/v1", "[2001:db8::1"),
        ("https://2001:db8::1/v1", "2001:db8::1"),
        ("https://::1:8443/v1", "::1:8443"),
        ("https://büro.example.org/v1", "büro.example.org"),
        (
            "https://user:SecretToken77@bad_host.example.org/v1?token=RawTok",
            "SecretToken77",
        ),
    ],
)
def test_eu_api_base_url_strict_validation_and_error_redaction(
    bad_url: str,
    sensitive_token: str,
) -> None:
    """Malformed, non-HTTPS, credential-bearing, or bad-port URLs fail without leaking input."""
    with pytest.raises(ValidationError, match="EU_API_BASE_URL") as exc_info:
        _make_settings(EU_API_BASE_URL=bad_url)

    rendered = str(exc_info.value)
    assert bad_url not in rendered
    assert sensitive_token not in rendered


def test_provider_modules_are_import_safe_and_errors_redact_secrets() -> None:
    """Importing settings/factory triggers no network I/O and errors hide secret values."""
    probe = (
        "import socket; "
        "socket.create_connection = lambda *a, **k: (_ for _ in ()).throw("
        "AssertionError('unexpected network call')); "
        "import studyreg.config.settings as s; "
        "import studyreg.providers.factory as f; "
        "assert s.get_settings.cache_info().currsize == 0; "
        "assert callable(f.create_embedding_provider) and callable(f.create_llm_client)"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr

    secret_val = "SuperSecretToken#2026"
    cfg = Settings.model_construct(**_make_settings().model_dump())
    object.__setattr__(
        cfg,
        "EMBEDDING_PROVIDER",
        f"https://user:{secret_val}@bad.example.com/v1?api_key={secret_val}",
    )
    with pytest.raises(ProviderConfigurationError) as exc_info:
        create_embedding_provider(cfg)

    rendered = str(exc_info.value)
    assert secret_val not in rendered
    assert "user:" not in rendered
