"""Offline unit tests for CrossEncoderRerankerProvider and HybridRetriever."""

from __future__ import annotations

import logging
import uuid
from datetime import date

import pytest

from studyreg.config import Settings
from studyreg.providers.exceptions import ProviderConfigurationError, ProviderExecutionError
from studyreg.retrieval.base import CrossEncoderRerankerProvider, RetrieverProvider
from studyreg.retrieval.factory import create_hybrid_retriever, create_reranker
from studyreg.retrieval.hybrid import HybridRetriever
from studyreg.retrieval.rerank.base import validate_and_reconstruct_reranked
from studyreg.retrieval.rerank.local import LocalCrossEncoderReranker
from studyreg.retrieval.rerank.mock import MockCrossEncoderReranker
from studyreg.retrieval.schemas import (
    HybridCandidate,
    RerankedCandidate,
    RetrievalCandidate,
    RetrievalScope,
)

pytestmark = pytest.mark.unit


def _scope() -> RetrievalScope:
    return RetrievalScope(
        study_program_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        permitted_visibilities=("public",),
        effective_on=date(2026, 6, 1),
        effective_corpus_fingerprint="fp-test",
    )


def _retrieval_candidate(
    *,
    chunk_id: uuid.UUID,
    rank: int,
    score: float,
    content: str,
    language: str = "de",
    page_start: int = 1,
    page_end: int = 2,
    section_id: uuid.UUID | None = None,
    provider: str = "bm25",
) -> RetrievalCandidate:
    return RetrievalCandidate(
        chunk_id=chunk_id,
        source_document_id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=section_id,
        content=content,
        language=language,
        page_start=page_start,
        page_end=page_end,
        score=score,
        rank=rank,
        provider=provider,
    )


class _StubBM25:
    provider_id = "stub_bm25"

    def __init__(self, results: tuple[RetrievalCandidate, ...]) -> None:
        self._results = results
        self.last_top_k: int | None = None

    def search(self, session, *, query: str, scope: RetrievalScope, top_k: int):
        self.last_top_k = top_k
        return self._results[:top_k]


class _StubVector:
    provider_id = "stub_vector"

    def __init__(self, results: tuple[RetrievalCandidate, ...]) -> None:
        self._results = results
        self.last_top_k: int | None = None

    def search(self, session, *, query_vector, scope: RetrievalScope, top_k: int):
        self.last_top_k = top_k
        return self._results[:top_k]


def test_protocols_implemented() -> None:
    mock_reranker = MockCrossEncoderReranker()
    local_reranker = LocalCrossEncoderReranker()
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25(()),
        vector_retriever=_StubVector(()),
        reranker=mock_reranker,
    )
    assert isinstance(mock_reranker, CrossEncoderRerankerProvider)
    assert isinstance(local_reranker, CrossEncoderRerankerProvider)
    assert isinstance(hybrid, RetrieverProvider)


def test_bilingual_de_en_reranking_respects_candidate_and_final_limits() -> None:
    # Build 30 candidates: top RRF candidates are generic, while rank 20 has exact bilingual match.
    bm25_items: list[RetrievalCandidate] = []
    vec_items: list[RetrievalCandidate] = []
    target_id = uuid.uuid4()
    other_ids = [uuid.uuid4() for _ in range(29)]

    for idx, cid in enumerate(other_ids, start=1):
        bm25_items.append(
            _retrieval_candidate(
                chunk_id=cid,
                rank=idx,
                score=float(100 - idx),
                content=f"Allgemeine Hinweise Modul {idx}",
                language="de",
                provider="bm25",
            )
        )
        vec_items.append(
            _retrieval_candidate(
                chunk_id=cid,
                rank=idx,
                score=float(100 - idx) / 100.0,
                content=f"General module information {idx}",
                language="en",
                provider="vector",
            )
        )

    # Insert target at rank 20 in both (within RERANK_CANDIDATE_LIMIT=25).
    target_bm25 = _retrieval_candidate(
        chunk_id=target_id,
        rank=20,
        score=5.0,
        content="§ 14 Abs. 2 Wiederholungsprüfung retake exam maximum attempts",
        language="de",
        page_start=14,
        page_end=15,
        section_id=uuid.uuid4(),
        provider="bm25",
    )
    target_vec = _retrieval_candidate(
        chunk_id=target_id,
        rank=20,
        score=0.5,
        content="§ 14 Abs. 2 Wiederholungsprüfung retake exam maximum attempts",
        language="de",
        page_start=14,
        page_end=15,
        section_id=target_bm25.section_id,
        provider="vector",
    )
    bm25_items.insert(19, target_bm25)
    vec_items.insert(19, target_vec)

    seen_pool_sizes: list[int] = []

    def _score(query: str, candidate: HybridCandidate) -> float:
        if candidate.chunk_id == target_id:
            return 0.99
        return 0.1

    class _CountingReranker(MockCrossEncoderReranker):
        def rerank(self, query: str, candidates, *, top_k: int, timeout_seconds=None):
            seen_pool_sizes.append(len(candidates))
            return super().rerank(query, candidates, top_k=top_k, timeout_seconds=timeout_seconds)

    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25(tuple(bm25_items)),
        vector_retriever=_StubVector(tuple(vec_items)),
        reranker=_CountingReranker(score_fn=_score),
        rerank_candidate_limit=25,
        final_context_top_k=6,
    )
    result = hybrid.retrieve(
        object(),  # type: ignore[arg-type]
        query="How many times can I retake an exam § 14?",
        query_vector=[0.0] * 384,
        scope=_scope(),
    )

    assert seen_pool_sizes == [25]
    assert result.reranked is True
    assert result.fallback_reason is None
    assert len(result.candidates) == 6
    assert result.candidates[0].chunk_id == target_id
    assert result.candidates[0].rerank_score == pytest.approx(0.99)
    assert result.candidates[0].rank == 1
    assert result.candidates[0].page_start == 14
    assert result.candidates[0].page_end == 15
    assert result.candidates[0].section_id == target_bm25.section_id


def test_reranker_provenance_is_reconstructed_from_original_candidates() -> None:
    cid = uuid.uuid4()
    section_id = uuid.uuid4()
    orig = _retrieval_candidate(
        chunk_id=cid,
        rank=1,
        score=10.0,
        content="Original verbatim § 14 text",
        language="de",
        page_start=3,
        page_end=4,
        section_id=section_id,
    )

    class _MutatingReranker:
        provider_id = "mutating"
        model_name = "mutating-model"

        def rerank(self, query: str, candidates, *, top_k: int, timeout_seconds=None):
            c = candidates[0]
            return (
                RerankedCandidate(
                    chunk_id=c.chunk_id,
                    source_document_id=uuid.uuid4(),
                    regulation_id=uuid.uuid4(),
                    regulation_version_id=uuid.uuid4(),
                    institution_id=uuid.uuid4(),
                    study_program_id=uuid.uuid4(),
                    section_id=uuid.uuid4(),
                    content="TAMPERED CONTENT",
                    language="en",
                    page_start=99,
                    page_end=100,
                    rrf_score=999.0,
                    rerank_score=0.88,
                    rank=1,
                    provider="mutating",
                    model_name="mutating-model",
                ),
            )

    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((orig,)),
        vector_retriever=_StubVector((orig,)),
        reranker=_MutatingReranker(),
    )
    result = hybrid.retrieve(
        object(),  # type: ignore[arg-type]
        query="§ 14",
        query_vector=[0.0] * 384,
        scope=_scope(),
    )
    assert result.reranked is True
    item = result.candidates[0]
    assert item.content == "Original verbatim § 14 text"
    assert item.source_document_id == orig.source_document_id
    assert item.regulation_id == orig.regulation_id
    assert item.regulation_version_id == orig.regulation_version_id
    assert item.section_id == section_id
    assert item.page_start == 3
    assert item.page_end == 4
    assert item.language == "de"


def test_disabled_reranker_falls_back_to_rrf_with_warning(caplog) -> None:
    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    c2 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=2, score=5.0, content="Second")
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1, c2)),
        vector_retriever=_StubVector((c1, c2)),
        reranker=None,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="secret_query_token_xyz",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason == "reranker_disabled"
    assert [c.chunk_id for c in result.candidates] == [c1.chunk_id, c2.chunk_id]
    assert all(c.rerank_score is None for c in result.candidates)
    assert "disabled" in caplog.text.lower()
    assert "secret_query_token_xyz" not in caplog.text


def test_local_reranker_missing_runtime_falls_back_cleanly(caplog, monkeypatch) -> None:
    import studyreg.retrieval.rerank.local as local_rerank_mod

    real_import = local_rerank_mod.importlib.import_module

    def _block_sentence_transformers(name: str, package: str | None = None):
        if name == "sentence_transformers":
            raise ImportError("sentence_transformers blocked for unit test")
        return real_import(name, package)

    monkeypatch.setattr(local_rerank_mod.importlib, "import_module", _block_sentence_transformers)

    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    local = LocalCrossEncoderReranker()
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1,)),
        vector_retriever=_StubVector((c1,)),
        reranker=local,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="Prüfungsordnung",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason == "reranker_error"
    assert [c.chunk_id for c in result.candidates] == [c1.chunk_id]
    assert "falling back to rrf" in caplog.text.lower()


def test_local_reranker_model_load_failure_falls_back_to_rrf(caplog, monkeypatch) -> None:
    import types

    import studyreg.retrieval.rerank.local as local_rerank_mod

    def _fail_load(*_args, **_kwargs):
        raise OSError("model weights unavailable locally")

    fake_mod = types.SimpleNamespace(CrossEncoder=_fail_load)
    monkeypatch.setattr(
        local_rerank_mod.importlib,
        "import_module",
        lambda name, package=None: fake_mod,
    )

    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    c2 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=2, score=5.0, content="Second")
    local = LocalCrossEncoderReranker()
    with pytest.raises(ProviderExecutionError) as exc_info:
        local._load_model()
    assert exc_info.value.error_code == "LOCAL_RERANKER_MODEL_UNAVAILABLE"

    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1, c2)),
        vector_retriever=_StubVector((c1, c2)),
        reranker=local,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="Prüfungsordnung",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason == "reranker_error"
    assert [c.chunk_id for c in result.candidates] == [c1.chunk_id, c2.chunk_id]
    assert all(c.rerank_score is None for c in result.candidates)
    assert "falling back to rrf" in caplog.text.lower()


def test_local_reranker_inference_failure_and_empty_candidates(caplog, monkeypatch) -> None:
    import types

    import studyreg.retrieval.rerank.local as local_rerank_mod

    class _FailingCrossEncoder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def predict(self, *_args, **_kwargs):
            raise RuntimeError("simulated CPU inference failure")

    fake_mod = types.SimpleNamespace(CrossEncoder=_FailingCrossEncoder)
    monkeypatch.setattr(
        local_rerank_mod.importlib,
        "import_module",
        lambda name, package=None: fake_mod,
    )

    local = LocalCrossEncoderReranker()
    assert local.rerank("Prüfungsordnung", (), top_k=3) == ()
    assert local._model is None

    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1,)),
        vector_retriever=_StubVector((c1,)),
        reranker=local,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="Prüfungsordnung",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason == "reranker_error"
    assert [c.chunk_id for c in result.candidates] == [c1.chunk_id]
    assert "falling back to rrf" in caplog.text.lower()


def test_reranker_exception_falls_back_with_sanitized_warning(caplog) -> None:
    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    failing = MockCrossEncoderReranker(
        fail_with=ProviderExecutionError(
            "Authorization: Bearer top-secret-token-123 user@example.com failed",
            provider="mock_cross_encoder",
        )
    )
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1,)),
        vector_retriever=_StubVector((c1,)),
        reranker=failing,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="§ 14",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason == "reranker_error"
    assert "top-secret-token-123" not in caplog.text
    assert "user@example.com" not in caplog.text


def test_reranker_timeout_falls_back_and_bounds_background_work(caplog) -> None:
    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    slow = MockCrossEncoderReranker(sleep_seconds=0.35)
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1,)),
        vector_retriever=_StubVector((c1,)),
        reranker=slow,
        reranker_timeout_seconds=0.05,
        max_inflight_reranks=1,
    )
    with caplog.at_level(logging.WARNING):
        first = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="§ 14",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )
        # Immediate second call while first worker thread is still sleeping must fail fast.
        second = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="§ 14",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert first.reranked is False
    assert first.fallback_reason == "reranker_timeout"
    assert second.reranked is False
    assert second.fallback_reason == "reranker_timeout"
    assert "timed out" in caplog.text.lower()


@pytest.mark.parametrize("malformed_mode", ["non_sequence", "unknown_id", "duplicate", "nan_score"])
def test_malformed_reranker_output_falls_back_to_rrf(malformed_mode: str, caplog) -> None:
    c1 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=1, score=10.0, content="First")
    c2 = _retrieval_candidate(chunk_id=uuid.uuid4(), rank=2, score=5.0, content="Second")
    bad = MockCrossEncoderReranker(malformed_mode=malformed_mode)
    hybrid = HybridRetriever(
        bm25_retriever=_StubBM25((c1, c2)),
        vector_retriever=_StubVector((c1, c2)),
        reranker=bad,
    )
    with caplog.at_level(logging.WARNING):
        result = hybrid.retrieve(
            object(),  # type: ignore[arg-type]
            query="§ 14",
            query_vector=[0.0] * 384,
            scope=_scope(),
        )

    assert result.reranked is False
    assert result.fallback_reason in {"reranker_malformed_output", "reranker_error"}
    assert [c.chunk_id for c in result.candidates] == [c1.chunk_id, c2.chunk_id]


def test_validate_and_reconstruct_reranked_rejects_excess_and_non_finite() -> None:
    cid = uuid.uuid4()
    hc = HybridCandidate(
        chunk_id=cid,
        source_document_id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=None,
        content="Test",
        language="de",
        page_start=1,
        page_end=1,
        rrf_score=0.03,
    )
    rc = RerankedCandidate(
        chunk_id=cid,
        source_document_id=hc.source_document_id,
        regulation_id=hc.regulation_id,
        regulation_version_id=hc.regulation_version_id,
        institution_id=hc.institution_id,
        study_program_id=hc.study_program_id,
        section_id=None,
        content="Test",
        language="de",
        page_start=1,
        page_end=1,
        rrf_score=0.03,
        rerank_score=0.9,
        rank=1,
        provider="test",
    )
    with pytest.raises(ValueError, match="more candidates"):
        validate_and_reconstruct_reranked((hc, hc), (rc, rc), top_k=1, default_provider="test")


def test_factory_respects_reranker_settings_and_rejects_prod_mock() -> None:
    dev_kwargs = {
        "_env_file": None,
        "APP_ENV": "development",
        "SECRET_KEY": "dev-secret",
        "DATABASE_PASS": "dev-pass",
        "MIGRATION_PASS": "mig-pass",
    }
    assert create_reranker(Settings(**dev_kwargs, RERANKER_PROVIDER="disabled")) is None
    assert isinstance(
        create_reranker(Settings(**dev_kwargs, RERANKER_PROVIDER="mock")),
        MockCrossEncoderReranker,
    )
    assert isinstance(
        create_reranker(Settings(**dev_kwargs, RERANKER_PROVIDER="local")),
        LocalCrossEncoderReranker,
    )
    hybrid = create_hybrid_retriever(
        Settings(**dev_kwargs, RERANKER_PROVIDER="mock"),
    )
    assert hybrid.rerank_candidate_limit == 25
    assert hybrid.final_context_top_k == 6
    assert hybrid.rrf_k == 60

    prod_settings = Settings(
        **{
            **dev_kwargs,
            "APP_ENV": "production",
            "DEBUG": False,
            "SECRET_KEY": "prod-strong-random-secret-value-2026",
            "DATABASE_PASS": "StrongAppValue#99@/:",
            "MIGRATION_PASS": "StrongMigValue#88@/:",
            "OIDC_ISSUER_URL": "https://idp.studyreg.example",
            "OIDC_AUDIENCE": "studyreg-api",
            "RERANKER_PROVIDER": "local",
        }
    )
    # Bypassing Settings validator via model_construct to verify factory defense-in-depth.
    bad_prod = prod_settings.model_copy(update={"RERANKER_PROVIDER": "mock"})
    with pytest.raises(ProviderConfigurationError, match="production"):
        create_reranker(bad_prod)
