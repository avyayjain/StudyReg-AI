"""Offline unit tests for scoped BM25 and Reciprocal Rank Fusion."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime

import pytest

from studyreg.models import Institution, StudyProgram
from studyreg.models.enums import GlobalRole
from studyreg.retrieval.lexical.scoped_python import (
    ScopedPythonBM25Retriever,
    _BM25Index,
    tokenize,
)
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import RetrievalCandidate, RetrievalScope
from studyreg.retrieval.scope import build_retrieval_scope
from studyreg.retrieval.vector.pgvector import PgvectorRetriever
from studyreg.security.principals import HumanPrincipal

pytestmark = pytest.mark.unit


def _candidate(*, chunk_id: uuid.UUID, rank: int, score: float, content: str) -> RetrievalCandidate:
    source_id = uuid.uuid4()
    return RetrievalCandidate(
        chunk_id=chunk_id,
        source_document_id=source_id,
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=None,
        content=content,
        language="de",
        page_start=1,
        page_end=1,
        score=score,
        rank=rank,
        provider="test",
    )


def test_bm25_exact_identifier_and_true_scoring() -> None:
    ids = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    index = _BM25Index(
        (
            (ids[0], "§ 14 Abs. 2 Wiederholungsprüfung"),
            (ids[1], "Die Prüfungsordnung erlaubt eine Wiederholung."),
            (ids[2], "Bachelorarbeit Abschlussmodul"),
        )
    )

    ranked = index.search("§ 14", 2)
    assert ranked
    assert index.chunks[ranked[0][0]][0] == ids[0]


def test_bm25_empty_and_overlimit_queries_are_safe() -> None:
    index = _BM25Index(((uuid.uuid4(), "Prüfungsordnung"),))
    assert index.search("", 10) == []


def test_bm25_tokenization_preserves_section_sign_and_citations() -> None:
    assert tokenize("§14") == ["§14"]
    assert tokenize("§ 14") == ["§14"]
    assert tokenize("§ 14 Abs. 2") == ["§14", "abs", "2"]
    assert tokenize("§14 Abs.2") == ["§14", "abs", "2"]
    assert tokenize("§ 15 Abs. 1") == ["§15", "abs", "1"]

    spaced_id = uuid.uuid4()
    compact_id = uuid.uuid4()
    compact_sub_id = uuid.uuid4()
    other_sub_id = uuid.uuid4()
    other_id = uuid.uuid4()
    index = _BM25Index(
        (
            (spaced_id, "§ 14 Prüfungsanmeldung"),
            (compact_id, "§14 Wiederholungsprüfung"),
            (compact_sub_id, "§14 Abs.2 Bestehen der Prüfung"),
            (other_sub_id, "§14 Abs.1 Zulassung zur Prüfung"),
            (other_id, "Allgemeine Hinweise zum Studium"),
        )
    )

    q_compact = index.search("§14", 5)
    assert spaced_id in {index.chunks[idx][0] for idx, _ in q_compact}
    assert compact_id in {index.chunks[idx][0] for idx, _ in q_compact}
    assert other_id not in {index.chunks[idx][0] for idx, _ in q_compact}

    q_spaced = index.search("§ 14", 5)
    assert compact_id in {index.chunks[idx][0] for idx, _ in q_spaced}
    assert spaced_id in {index.chunks[idx][0] for idx, _ in q_spaced}

    q_sub = index.search("§ 14 Abs. 2", 2)
    assert index.chunks[q_sub[0][0]][0] == compact_sub_id
    assert q_sub[0][1] > q_sub[1][1]


def test_bm25_section_14_does_not_match_section_140() -> None:
    sec_14_id = uuid.uuid4()
    sec_140_id = uuid.uuid4()
    index = _BM25Index(
        (
            (sec_14_id, "§ 14 Wiederholungsprüfung"),
            (sec_140_id, "§ 140 Übergangsbestimmungen §140"),
        )
    )

    for query in ("§14", "§ 14"):
        matched_ids = {index.chunks[idx][0] for idx, _ in index.search(query, 10)}
        assert matched_ids == {sec_14_id}
        assert sec_140_id not in matched_ids


def test_retrieval_scope_cache_key_includes_effective_on() -> None:
    program_id = uuid.uuid4()
    institution_id = uuid.uuid4()
    scope_jan = RetrievalScope(
        study_program_id=program_id,
        institution_id=institution_id,
        permitted_visibilities=("public",),
        effective_on=date(2026, 1, 1),
        effective_corpus_fingerprint="a" * 64,
    )
    scope_jul = RetrievalScope(
        study_program_id=program_id,
        institution_id=institution_id,
        permitted_visibilities=("public",),
        effective_on=date(2026, 7, 1),
        effective_corpus_fingerprint="a" * 64,
    )
    scope_unbounded = RetrievalScope(
        study_program_id=program_id,
        institution_id=institution_id,
        permitted_visibilities=("public",),
        effective_on=None,
        effective_corpus_fingerprint="a" * 64,
    )

    assert (
        len(
            {
                scope_jan.cache_scope_key(),
                scope_jul.cache_scope_key(),
                scope_unbounded.cache_scope_key(),
            }
        )
        == 3
    )


def test_bm25_cache_does_not_reuse_across_effective_dates_or_changed_corpus() -> None:
    program_id = uuid.uuid4()
    institution_id = uuid.uuid4()
    regulation_id = uuid.uuid4()
    version_id = uuid.uuid4()
    source_id = uuid.uuid4()
    chunk_old = uuid.uuid4()
    chunk_new = uuid.uuid4()

    def _row(chunk_id: uuid.UUID, text: str):
        return (chunk_id, text, "de", 1, 1, None, source_id, regulation_id, version_id)

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakeSession:
        def __init__(self):
            self.rows = [_row(chunk_old, "Wiederholungsprüfung Regelung Alt")]

        def execute(self, _stmt):
            return _FakeResult(self.rows)

    session = _FakeSession()
    retriever = ScopedPythonBM25Retriever()

    scope_old_date = RetrievalScope(
        study_program_id=program_id,
        institution_id=institution_id,
        permitted_visibilities=("public",),
        effective_on=date(2025, 6, 1),
        effective_corpus_fingerprint="same-fingerprint",
    )
    first = retriever.search(
        session,  # type: ignore[arg-type]
        query="Wiederholungsprüfung",
        scope=scope_old_date,
        top_k=5,
    )
    assert [c.chunk_id for c in first] == [chunk_old]

    # Different effective_on date with different applicable rows must not reuse old index.
    session.rows = [_row(chunk_new, "Wiederholungsprüfung Regelung Neu")]
    scope_new_date = RetrievalScope(
        study_program_id=program_id,
        institution_id=institution_id,
        permitted_visibilities=("public",),
        effective_on=date(2026, 6, 1),
        effective_corpus_fingerprint="same-fingerprint",
    )
    second = retriever.search(
        session,  # type: ignore[arg-type]
        query="Wiederholungsprüfung",
        scope=scope_new_date,
        top_k=5,
    )
    assert [c.chunk_id for c in second] == [chunk_new]

    # Same scope key but changed corpus contents must rebuild index cleanly.
    chunk_updated = uuid.uuid4()
    session.rows = [_row(chunk_updated, "Wiederholungsprüfung Aktualisiert")]
    third = retriever.search(
        session,  # type: ignore[arg-type]
        query="Aktualisiert",
        scope=scope_new_date,
        top_k=5,
    )
    assert [c.chunk_id for c in third] == [chunk_updated]


@pytest.mark.parametrize("bad_rrf_k", [0, -1, -60, 1, 59, 61, 1.5, True, False])
def test_rrf_rejects_non_adr_60_values(bad_rrf_k: int | float | bool) -> None:
    chunk_a = uuid.uuid4()
    bm25 = (_candidate(chunk_id=chunk_a, rank=1, score=1.0, content="A"),)
    with pytest.raises(ValueError, match="60"):
        reciprocal_rank_fusion((("bm25", bm25),), rrf_k=bad_rrf_k)  # type: ignore[arg-type]


def test_rrf_is_deterministic_rank_only_and_deduplicates() -> None:
    chunk_a = uuid.uuid4()
    chunk_b = uuid.uuid4()
    bm25 = (
        _candidate(chunk_id=chunk_a, rank=1, score=10.0, content="A"),
        _candidate(chunk_id=chunk_b, rank=2, score=5.0, content="B"),
    )
    vector = (
        _candidate(chunk_id=chunk_b, rank=1, score=-0.1, content="B"),
        _candidate(chunk_id=chunk_a, rank=2, score=-0.2, content="A"),
    )

    first = reciprocal_rank_fusion(
        (("bm25", bm25), ("vector", vector)),
        rrf_k=60,
    )
    second = reciprocal_rank_fusion(
        (("bm25", bm25), ("vector", vector)),
        rrf_k=60,
    )
    assert first == second
    assert {item.chunk_id for item in first} == {chunk_a, chunk_b}
    assert first[0].rrf_score == pytest.approx(1.0 / 61.0 + 1.0 / 62.0)


def test_vector_query_validation_rejects_bad_inputs() -> None:
    retriever = PgvectorRetriever()
    with pytest.raises(ValueError, match="384"):
        retriever.search(object(), query_vector=[1.0] * 383, scope=None, top_k=10)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="numeric"):
        retriever.search(object(), query_vector=[1.0] * 383 + [True], scope=None, top_k=10)  # type: ignore[arg-type]


def test_build_retrieval_scope_derives_corpus_fingerprint() -> None:
    institution_id = uuid.uuid4()
    program_id = uuid.uuid4()
    institution = Institution(
        id=institution_id,
        name="Scope Test",
        is_active=True,
        corpus_fingerprint="1" * 64,
    )
    program = StudyProgram(
        id=program_id,
        institution_id=institution_id,
        program_code="SCOPE",
        title="Scope Program",
        degree_type="Master",
        default_language="de",
        is_active=True,
        corpus_fingerprint="2" * 64,
    )

    class _Session:
        def get(self, model, record_id):
            if model is Institution:
                return institution
            if model is StudyProgram:
                return program
            return None

    principal = HumanPrincipal(
        user_id=uuid.uuid4(),
        issuer="test",
        external_subject="scope",
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=datetime.now(UTC),
    )
    scope = build_retrieval_scope(
        principal,
        session=_Session(),  # type: ignore[arg-type]
        study_program_id=program_id,
        institution_id=institution_id,
    )
    expected = hashlib.sha256(
        f"program:{program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}".encode()
    ).hexdigest()
    assert scope.effective_corpus_fingerprint == expected
