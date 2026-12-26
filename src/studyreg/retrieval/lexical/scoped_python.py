"""Cross-platform scoped Okapi BM25 retrieval implementation."""

from __future__ import annotations

import math
import re
import threading
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Sequence

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from studyreg.models import (
    Chunk,
    Institution,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.retrieval.schemas import RetrievalCandidate, RetrievalScope

_SECTION_WHITESPACE_PATTERN = re.compile(r"§\s+(\d+)")
_ABBREV_DIGIT_PATTERN = re.compile(r"([A-Za-zÀ-ÖØ-öø-ÿ]+)\.(\d+)")
_TOKEN_PATTERN = re.compile(r"(?u)[A-Za-zÀ-ÖØ-öø-ÿ0-9§]+(?:[-./][A-Za-zÀ-ÖØ-öø-ÿ0-9§]+)*")
_GERMAN_UMLAUT_TABLE = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }
)


def tokenize(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFC", text)
    normalized = _SECTION_WHITESPACE_PATTERN.sub(r"§\1", normalized)
    normalized = _ABBREV_DIGIT_PATTERN.sub(r"\1. \2", normalized)
    return [
        token.lower().translate(_GERMAN_UMLAUT_TABLE)
        for token in _TOKEN_PATTERN.findall(normalized)
    ]


class _BM25Index:
    def __init__(self, chunks: Sequence[tuple[uuid.UUID, str]]) -> None:
        self.chunks = tuple(chunks)
        tokenized = [tokenize(text) for _, text in chunks]
        self.avgdl = (
            (sum(len(tokens) for tokens in tokenized) / len(tokenized)) if tokenized else 1.0
        )
        self.df: dict[str, int] = {}
        self.tf: list[dict[str, int]] = []
        for tokens in tokenized:
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            self.tf.append(counts)
            for token in counts:
                self.df[token] = self.df.get(token, 0) + 1
        self.document_count = len(tokenized)

    def search(self, query: str, top_k: int) -> list[tuple[int, float]]:
        query_tokens = tokenize(query)
        if not query_tokens or not self.chunks:
            return []
        scores: list[tuple[int, float]] = []
        for index, counts in enumerate(self.tf):
            length = sum(counts.values())
            score = 0.0
            for token in set(query_tokens):
                frequency = counts.get(token, 0)
                if frequency == 0:
                    continue
                df = self.df[token]
                idf = math.log(1.0 + (self.document_count - df + 0.5) / (df + 0.5))
                numerator = frequency * 2.5
                denominator = frequency + 1.5 * (1.0 - 0.75 + 0.75 * length / self.avgdl)
                score += idf * numerator / denominator
            if score > 0.0:
                scores.append((index, score))
        scores.sort(key=lambda item: (-item[1], str(self.chunks[item[0]][0])))
        return scores[:top_k]


class ScopedPythonBM25Retriever:
    """True in-process Okapi BM25 over PostgreSQL-pre-filtered scope partitions."""

    provider_id = "scoped_python_bm25"

    def __init__(self, *, max_cached_indexes: int = 64) -> None:
        if isinstance(max_cached_indexes, bool) or max_cached_indexes < 1:
            raise ValueError("max_cached_indexes must be positive.")
        self._max_cached_indexes = max_cached_indexes
        self._indexes: OrderedDict[str, _BM25Index] = OrderedDict()
        self._lock = threading.RLock()

    def _scope_where_clause(self, scope: RetrievalScope):
        effective_on = scope.effective_on
        explicit_link = True
        if effective_on is not None:
            explicit_link = (
                ProgramRegulationApplicability.effective_from.is_(None)
                | (ProgramRegulationApplicability.effective_from <= effective_on)
            ) & (
                ProgramRegulationApplicability.effective_to.is_(None)
                | (ProgramRegulationApplicability.effective_to >= effective_on)
            )
        applicability = or_(
            and_(
                Regulation.applicability_scope.in_(("program_specific", "shared")),
                exists(
                    select(ProgramRegulationApplicability.id).where(
                        ProgramRegulationApplicability.regulation_id == Regulation.id,
                        ProgramRegulationApplicability.institution_id == scope.institution_id,
                        ProgramRegulationApplicability.study_program_id == scope.study_program_id,
                        explicit_link,
                    )
                ),
            ),
            and_(
                Regulation.applicability_scope == "institution_wide",
                Regulation.institution_id == scope.institution_id,
            ),
        )

        version_predicate = (
            RegulationVersion.id == scope.regulation_version_id
            if scope.regulation_version_id is not None
            else RegulationVersion.is_current.is_(True)
        )
        eligibility = or_(
            SourceDocument.processing_status.in_(("completed", "partial")),
            and_(
                SourceDocument.processing_status == "degraded",
                SourceDocument.active_ingestion_job_id.is_not(None),
            ),
        )
        return (
            StudyProgram.id == scope.study_program_id,
            StudyProgram.is_active.is_(True),
            Institution.id == scope.institution_id,
            Institution.is_active.is_(True),
            applicability,
            Regulation.visibility.in_(scope.permitted_visibilities),
            version_predicate,
            eligibility,
        )

    def search(
        self,
        session: Session,
        *,
        query: str,
        scope: RetrievalScope,
        top_k: int,
    ) -> tuple[RetrievalCandidate, ...]:
        if isinstance(top_k, bool) or top_k < 1:
            raise ValueError("top_k must be positive.")

        stmt = (
            select(
                Chunk.id,
                Chunk.content,
                Chunk.language,
                Chunk.page_start,
                Chunk.page_end,
                Chunk.section_id,
                SourceDocument.id,
                Regulation.id,
                RegulationVersion.id,
            )
            .select_from(Chunk)
            .join(SourceDocument, SourceDocument.id == Chunk.source_document_id)
            .join(RegulationVersion, RegulationVersion.id == SourceDocument.regulation_version_id)
            .join(Regulation, Regulation.id == RegulationVersion.regulation_id)
            .join(Institution, Institution.id == Regulation.institution_id)
            .join(StudyProgram, StudyProgram.institution_id == Institution.id)
            .where(*self._scope_where_clause(scope))
            .distinct()
            .order_by(Chunk.id.asc())
        )
        rows = session.execute(stmt).all()
        current_chunks = tuple((row[0], row[1]) for row in rows)
        index_key = scope.cache_scope_key()
        with self._lock:
            index = self._indexes.get(index_key)
            if index is None or index.chunks != current_chunks:
                index = _BM25Index(current_chunks)
                self._indexes[index_key] = index
                self._indexes.move_to_end(index_key)
                if len(self._indexes) > self._max_cached_indexes:
                    self._indexes.popitem(last=False)
            else:
                self._indexes.move_to_end(index_key)
        ranked = index.search(query, top_k)

        row_by_chunk_id = {row[0]: row for row in rows}
        candidates: list[RetrievalCandidate] = []
        for rank, (index_position, score) in enumerate(ranked, start=1):
            row = row_by_chunk_id[index.chunks[index_position][0]]
            candidates.append(
                RetrievalCandidate(
                    chunk_id=row[0],
                    source_document_id=row[6],
                    regulation_id=row[7],
                    regulation_version_id=row[8],
                    institution_id=scope.institution_id,
                    study_program_id=scope.study_program_id,
                    section_id=row[5],
                    content=row[1],
                    language=row[2],
                    page_start=row[3],
                    page_end=row[4],
                    score=float(score),
                    rank=rank,
                    provider=self.provider_id,
                )
            )
        return tuple(candidates)
