"""Unit tests for Phase 0 Task 8A embedding & LLM provider abstractions, mocks, and factories."""

from __future__ import annotations

import importlib
import math
import socket
from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from studyreg.config import Settings
from studyreg.providers import (
    BaseEmbeddingProvider,
    EmbeddingBatchResult,
    EmbeddingProvider,
    EmbeddingQueryResult,
    EmbeddingValidationError,
    LLMClient,
    LLMGenerationRequest,
    LLMGenerationResponse,
    LLMMessage,
    LocalEmbeddingProvider,
    MockEmbeddingProvider,
    MockLLMClient,
    ProviderConfigurationError,
    ProviderError,
    ProviderExecutionError,
    ProviderTimeoutError,
    create_embedding_provider,
    create_llm_client,
    validate_embedding_batch,
    validate_embedding_vector,
)

pytestmark = pytest.mark.unit


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_ENV": "test",
        "SECRET_KEY": "provider-unit-test-secret",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "TestAppPass#123",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "TestMigPass#456",
        "EMBEDDING_PROVIDER": "mock",
        "EMBEDDING_MODEL": "mock-e5-small",
        "EMBEDDING_DIMENSIONS": 384,
        "LLM_PROVIDER": "mock",
        "LLM_MODEL": "mock-cpu-llm",
    }
    data.update(overrides)
    return Settings(**data)


def test_importing_providers_triggers_no_network_or_settings_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Importing provider modules performs zero network calls or hidden global setup."""

    def _forbid_socket(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network socket access is forbidden on provider import")

    monkeypatch.setattr(socket, "create_connection", _forbid_socket)
    monkeypatch.setattr(
        "studyreg.config.get_settings",
        lambda: (_ for _ in ()).throw(AssertionError("get_settings must not run on import")),
    )

    import studyreg.providers
    import studyreg.providers.embeddings
    import studyreg.providers.factory
    import studyreg.providers.llm

    for mod in (
        studyreg.providers.embeddings,
        studyreg.providers.llm,
        studyreg.providers.factory,
        studyreg.providers,
    ):
        importlib.reload(mod)


def test_protocol_conformance_for_mocks_and_structural_adapters() -> None:
    """Mocks and independent structural adapters satisfy runtime-checkable Protocols."""
    emb = MockEmbeddingProvider()
    llm = MockLLMClient()
    assert isinstance(emb, EmbeddingProvider)
    assert isinstance(llm, LLMClient)

    class _CustomPrefixedAdapter(BaseEmbeddingProvider):
        def _embed_query_raw(self, query: str) -> tuple[Sequence[float], None]:
            # Model-specific prefix applied inside adapter, never in generic interface.
            prefixed = f"query: {query}"
            return [float(len(prefixed)), 1.0, 0.0, 0.0], None

        def _embed_documents_raw(
            self, texts: Sequence[str]
        ) -> tuple[Sequence[Sequence[float]], None]:
            return [[float(len(f"passage: {t}")), 0.0, 1.0, 0.0] for t in texts], None

    adapter = _CustomPrefixedAdapter(provider_id="custom", model_id="e5-test", dimensions=4)
    assert isinstance(adapter, EmbeddingProvider)
    q_res = adapter.embed_query("Prüfungsordnung")
    d_res = adapter.embed_documents(["Prüfungsordnung"])
    assert q_res.vector != d_res.vectors[0]


def test_mock_embedding_determinism_dimensions_and_query_document_separation() -> None:
    """MockEmbeddingProvider returns repeatable unit vectors and separates query vs document."""
    provider_a = MockEmbeddingProvider(model_id="test-emb", dimensions=128)
    provider_b = MockEmbeddingProvider(model_id="test-emb", dimensions=128)

    q1 = provider_a.embed_query("Regelstudienzeit Informatik")
    q2 = provider_b.embed_query("Regelstudienzeit Informatik")
    assert isinstance(q1, EmbeddingQueryResult)
    assert q1.dimensions == 128
    assert len(q1.vector) == 128
    assert q1.vector == q2.vector
    assert all(math.isfinite(x) for x in q1.vector)

    d1 = provider_a.embed_documents(["Regelstudienzeit Informatik", "§ 14 Wiederholung"])
    assert isinstance(d1, EmbeddingBatchResult)
    assert d1.input_kind == "document"
    assert len(d1.vectors) == 2
    assert all(len(vec) == 128 and all(math.isfinite(x) for x in vec) for vec in d1.vectors)
    # Identical text must yield distinct vectors across query vs document modes.
    assert q1.vector != d1.vectors[0]


def test_vector_validation_rejects_wrong_dimensions_nan_inf_and_non_numeric() -> None:
    """Vector validators reject wrong dimensionality, NaN, Inf, booleans, and bad batches."""
    with pytest.raises(EmbeddingValidationError, match="dimension"):
        validate_embedding_vector([0.1, 0.2], expected_dimensions=4)

    for bad_val in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(EmbeddingValidationError, match="NaN or infinite"):
            validate_embedding_vector([0.1, bad_val, 0.3], expected_dimensions=3)

    with pytest.raises(EmbeddingValidationError, match="numeric"):
        validate_embedding_vector([True, 0.2, 0.3], expected_dimensions=3)  # type: ignore[list-item]

    with pytest.raises(EmbeddingValidationError, match="Expected 2"):
        validate_embedding_batch([[0.1, 0.2]], expected_count=2, expected_dimensions=2)

    class _FaultyProvider(BaseEmbeddingProvider):
        def _embed_query_raw(self, query: str) -> tuple[Sequence[float], None]:
            return [0.1, float("nan"), 0.2], None

        def _embed_documents_raw(
            self, texts: Sequence[str]
        ) -> tuple[Sequence[Sequence[float]], None]:
            return [[0.1, 0.2] for _ in texts], None

    faulty = _FaultyProvider(provider_id="faulty", model_id="bad", dimensions=3)
    with pytest.raises(EmbeddingValidationError, match="NaN or infinite"):
        faulty.embed_query("test")
    with pytest.raises(EmbeddingValidationError, match="dimension"):
        faulty.embed_documents(["doc"])


def test_mock_llm_client_typed_request_response_and_error_modes() -> None:
    """MockLLMClient handles typed requests, deterministic output, timeouts, and errors."""
    req = LLMGenerationRequest(
        system_prompt="Answer strictly from provided regulations.",
        messages=[LLMMessage(role="user", content="Wie viele ECTS hat die Bachelorarbeit?")],
        context_chunks=["§ 18 Abs. 1: Die Bachelorarbeit umfasst 12 ECTS-Leistungspunkte."],
        temperature=0.0,
        max_tokens=256,
        timeout_seconds=10.0,
    )

    client = MockLLMClient(model_id="mock-qwen")
    resp1 = client.generate(req)
    resp2 = client.generate(req)

    assert isinstance(resp1, LLMGenerationResponse)
    assert resp1 == resp2
    assert resp1.provider_id == "mock"
    assert resp1.model_id == "mock-qwen"
    assert resp1.finish_reason == "mock"
    assert resp1.usage is not None
    assert resp1.usage.total_tokens == (
        (resp1.usage.prompt_tokens or 0) + (resp1.usage.completion_tokens or 0)
    )

    timeout_client = MockLLMClient(simulate_timeout=True)
    with pytest.raises(ProviderTimeoutError, match="timeout"):
        timeout_client.generate(req)

    err_client = MockLLMClient(simulate_error=True)
    with pytest.raises(ProviderExecutionError, match="failure"):
        err_client.generate(req)


def test_settings_provider_validation_accepts_known_and_rejects_unknown() -> None:
    """Settings accepts mock/eu_api/local (case-insensitive) and rejects unknown providers."""
    for provider in ("mock", "EU_API", "Local"):
        s = _make_settings(EMBEDDING_PROVIDER=provider, LLM_PROVIDER=provider)
        assert s.EMBEDDING_PROVIDER == provider.lower()
        assert s.LLM_PROVIDER == provider.lower()

    for bad_provider in ("openai", "ollama", "azure", ""):
        with pytest.raises(ValidationError):
            _make_settings(EMBEDDING_PROVIDER=bad_provider)
        with pytest.raises(ValidationError):
            _make_settings(LLM_PROVIDER=bad_provider)


def test_factories_require_explicit_supported_providers_with_no_silent_fallback() -> None:
    """Factories build mock providers from Settings and fail explicitly on unimplemented ones."""
    mock_settings = _make_settings(
        EMBEDDING_PROVIDER="mock",
        EMBEDDING_MODEL="mock-e5",
        EMBEDDING_DIMENSIONS=256,
        LLM_PROVIDER="mock",
        LLM_MODEL="mock-llm",
    )

    emb1 = create_embedding_provider(mock_settings)
    emb2 = create_embedding_provider(mock_settings)
    assert isinstance(emb1, MockEmbeddingProvider)
    assert emb1 is not emb2  # No hidden global singleton
    assert emb1.dimensions == 256
    assert emb1.model_id == "mock-e5"

    llm1 = create_llm_client(mock_settings)
    llm2 = create_llm_client(mock_settings)
    assert isinstance(llm1, MockLLMClient)
    assert llm1 is not llm2
    assert llm1.model_id == "mock-llm"

    local_cfg = _make_settings(EMBEDDING_PROVIDER="local")
    local_emb = create_embedding_provider(local_cfg)
    assert isinstance(local_emb, LocalEmbeddingProvider)

    for unimplemented in ("eu_api",):
        emb_cfg = _make_settings(EMBEDDING_PROVIDER=unimplemented)
        with pytest.raises(ProviderConfigurationError, match="no silent fallback"):
            create_embedding_provider(emb_cfg)

        llm_cfg = _make_settings(LLM_PROVIDER=unimplemented)
        with pytest.raises(ProviderConfigurationError, match="no silent fallback"):
            create_llm_client(llm_cfg)


def test_provider_exceptions_scrub_secrets_headers_urls_and_paths() -> None:
    """ProviderError subclasses never retain bearer tokens, headers, DB URLs, or file paths."""
    secret_token = "sk-super-secret-token-123456"
    raw_pw = "SuperSecretPass#99"
    exc = ProviderError(
        (
            f"Call to https://user:{raw_pw}@eu.example.com/v1 failed; "
            f"Authorization: Bearer {secret_token}; x-api-key: {secret_token}; "
            r"config at C:\Users\admin\secrets.txt"
        ),
        provider="eu_api",
    )
    msg = str(exc)
    assert secret_token not in msg
    assert raw_pw not in msg
    assert "C:\\Users" not in msg
    assert "<redacted-credential>" in msg
    assert "<redacted-path>" in msg


@pytest.mark.parametrize(
    "parameter",
    [
        "api_key",
        "access_token",
        "token",
        "client_secret",
    ],
)
def test_provider_error_redacts_sensitive_url_query_parameters(parameter: str) -> None:
    secret = "very-secret-value-123"
    exc = ProviderError(
        f"https://api.example.com/v1?{parameter}={secret}&region=eu",
        provider="eu_api",
    )

    message = str(exc)

    assert secret not in message
    assert f"{parameter}=%2A%2A%2A" in message
    assert "region=eu" in message


def test_provider_error_redacts_url_encoded_sensitive_query_parameter() -> None:
    secret = "encoded-secret-456"
    exc = ProviderError(
        f"https://api.example.com/v1?client%5Fsecret={secret}",
        provider="eu_api",
    )

    assert secret not in str(exc)
