"""Unit regression tests for Phase 2G security headers, rate limiting, caching, and LLM retry."""

from __future__ import annotations

import json
import threading
import types
import uuid
from datetime import date

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from studyreg.api import create_app
from studyreg.api.rate_limit import InMemoryRateLimiter, client_rate_limit_key, enforce_rate_limit
from studyreg.config import Settings
from studyreg.metrics import metrics
from studyreg.providers.exceptions import ProviderExecutionError
from studyreg.providers.schemas import LLMGenerationResponse
from studyreg.qa.cache import ExactAnswerCache, build_answer_cache_key
from studyreg.qa.provider import PROMPT_VERSION, LLMAnswerGenerationProvider
from studyreg.qa.schemas import EvidenceItem, QACitation, QAResult


def _settings(*, app_env: str = "test") -> Settings:
    return Settings(
        _env_file=None,
        APP_ENV=app_env,  # type: ignore[arg-type]
        SECRET_KEY=SecretStr("phase2g-unit-secret-key-2026-test"),
        DATABASE_PASS=SecretStr("phase2g-unit-db-pass"),
        MIGRATION_PASS=SecretStr("phase2g-unit-mig-pass"),
        EMBEDDING_PROVIDER="mock",
        RERANKER_PROVIDER="mock",
        LLM_PROVIDER="mock",
    )


def _evidence(cid: uuid.UUID | None = None, text: str = "30 ECTS") -> EvidenceItem:
    return EvidenceItem(
        evidence_id="E1",
        chunk_id=cid or uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=None,
        content=text,
        sanitized_context_text=text,
        language="en",
        page_start=1,
        page_end=1,
        rrf_score=0.03,
        rerank_score=1.0,
        rank=1,
    )


def _answered(cid: uuid.UUID) -> QAResult:
    return QAResult(
        status="answered",
        abstained=False,
        answer="The master thesis carries 30 ECTS.",
        citations=(
            QACitation(
                chunk_id=cid,
                source_document_id=uuid.uuid4(),
                regulation_id=uuid.uuid4(),
                regulation_version_id=uuid.uuid4(),
                section_id=None,
                page_start=1,
                page_end=1,
                language="en",
                excerpt="30 ECTS",
                rrf_score=0.03,
                rerank_score=1.0,
            ),
        ),
        abstention_reason=None,
        reranked=True,
        retrieval_fallback_reason=None,
        provider_id="local",
        model_id="qwen2.5-1.5b-instruct-q4_k_m.gguf",
    )


def test_security_headers_and_no_hsts_over_http() -> None:
    app = create_app(_settings(app_env="test"))
    client = TestClient(app)
    res = client.get("/health")
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert res.headers["Referrer-Policy"] == "no-referrer"
    assert "camera=()" in res.headers["Permissions-Policy"]
    assert "frame-ancestors 'none'" in res.headers["Content-Security-Policy"]
    assert "Strict-Transport-Security" not in res.headers


def test_rate_limiter_enforces_429_bounds_keys_and_ignores_spoofed_xff() -> None:
    now = [100.0]
    limiter = InMemoryRateLimiter(
        max_requests=2, window_seconds=60.0, max_keys=2, clock=lambda: now[0]
    )
    assert limiter.check("k1") == (True, 0)
    assert limiter.check("k1") == (True, 0)
    allowed, retry = limiter.check("k1")
    assert allowed is False and retry >= 1

    # Bounded LRU eviction keeps len <= max_keys
    limiter.check("k2")
    limiter.check("k3")
    assert len(limiter) == 2

    # Window reset allows requests again
    now[0] += 61.0
    assert limiter.check("k3") == (True, 0)

    # Spoofed X-Forwarded-For must NOT change IP key
    req = types.SimpleNamespace(
        client=types.SimpleNamespace(host="127.0.0.1"),
        headers={"X-Forwarded-For": "1.2.3.4"},
    )
    assert client_rate_limit_key(req, bucket="qa") == "qa:ip:127.0.0.1"  # type: ignore[arg-type]
    assert client_rate_limit_key(req, user_id="u1", bucket="qa") == "qa:user:u1"  # type: ignore[arg-type]

    metrics.reset()
    lim2 = InMemoryRateLimiter(max_requests=1, window_seconds=60.0)
    enforce_rate_limit(lim2, req, user_id="u1", bucket="qa")  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as exc:
        enforce_rate_limit(lim2, req, user_id="u1", bucket="qa")  # type: ignore[arg-type]
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 1
    assert metrics.snapshot()["rate_limit_rejections"] == 1


def test_exact_answer_cache_scope_evidence_expiry_and_concurrency() -> None:
    now = [0.0]
    cache = ExactAnswerCache(max_entries=2, ttl_seconds=60.0, clock=lambda: now[0])
    cid = uuid.uuid4()
    ev = _evidence(cid, "30 ECTS")
    inst = uuid.uuid4()
    prog = uuid.uuid4()

    k1 = build_answer_cache_key(
        question="How many ECTS?",
        institution_id=inst,
        study_program_id=prog,
        regulation_version_id=None,
        effective_on=date(2026, 1, 1),
        evidence=[ev],
        prompt_version=PROMPT_VERSION,
        provider_id="local",
        model_id="m1",
    )
    k_other_prog = build_answer_cache_key(
        question="How many ECTS?",
        institution_id=inst,
        study_program_id=uuid.uuid4(),
        regulation_version_id=None,
        effective_on=date(2026, 1, 1),
        evidence=[ev],
        prompt_version=PROMPT_VERSION,
        provider_id="local",
        model_id="m1",
    )
    k_changed_ev = build_answer_cache_key(
        question="How many ECTS?",
        institution_id=inst,
        study_program_id=prog,
        regulation_version_id=None,
        effective_on=date(2026, 1, 1),
        evidence=[_evidence(cid, "25 ECTS")],
        prompt_version=PROMPT_VERSION,
        provider_id="local",
        model_id="m1",
    )
    assert k1 != k_other_prog
    assert k1 != k_changed_ev

    res = _answered(cid)
    cache.put(k1, res)
    assert cache.get(k1, valid_chunk_ids={cid}) == res
    # Rejects if current authorized evidence no longer contains citation chunk_id
    assert cache.get(k1, valid_chunk_ids={uuid.uuid4()}) is None

    # Never caches abstentions
    abstained = QAResult(
        status="abstained",
        abstained=True,
        answer="Cannot answer.",
        citations=(),
        abstention_reason="insufficient_evidence",
        reranked=True,
        retrieval_fallback_reason=None,
    )
    cache.put("abstain-key", abstained)
    assert cache.get("abstain-key", valid_chunk_ids={cid}) is None

    # TTL expiration
    cache.put(k1, res)
    now[0] += 61.0
    assert cache.get(k1, valid_chunk_ids={cid}) is None

    # Concurrent safety smoke
    errors: list[Exception] = []

    def _worker(i: int) -> None:
        try:
            cache.put(f"k-{i}", res)
            cache.get(f"k-{i}", valid_chunk_ids={cid})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(cache) <= 2


def test_llm_answer_provider_bounded_retry_on_malformed_json() -> None:
    cid = uuid.uuid4()
    ev = _evidence(cid)

    class _SequenceLLM:
        provider_id = "local"
        model_id = "qwen2.5-1.5b"

        def __init__(self, texts: list[str]) -> None:
            self._texts = texts
            self.calls = 0

        def generate(self, _req) -> LLMGenerationResponse:
            txt = self._texts[self.calls]
            self.calls += 1
            return LLMGenerationResponse(
                text=txt, provider_id=self.provider_id, model_id=self.model_id
            )

    # First malformed, second valid abstention -> succeeds on retry
    llm_ok = _SequenceLLM(
        [
            "not json",
            json.dumps(
                {
                    "status": "abstained",
                    "answer": "",
                    "cited_chunk_ids": [],
                    "abstention_reason": "insufficient_evidence",
                }
            ),
        ]
    )
    draft = LLMAnswerGenerationProvider(llm_ok, max_malformed_retries=1).generate_answer(
        question="Cafeteria pizza?", evidence=[ev]
    )
    assert llm_ok.calls == 2
    assert draft.status == "abstained"
    assert draft.abstention_reason == "insufficient_evidence"

    # Both malformed -> raises MALFORMED_QA_OUTPUT after bounded retry
    llm_bad = _SequenceLLM(["bad1", "bad2"])
    with pytest.raises(ProviderExecutionError) as exc:
        LLMAnswerGenerationProvider(llm_bad, max_malformed_retries=1).generate_answer(
            question="Cafeteria pizza?", evidence=[ev]
        )
    assert llm_bad.calls == 2
    assert exc.value.error_code == "MALFORMED_QA_OUTPUT"
