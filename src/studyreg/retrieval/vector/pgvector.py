"""pgvector cosine retrieval behind the vector provider protocol."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from studyreg.models import (
    Chunk,
    ChunkEmbedding,
    Institution,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.retrieval.schemas import RetrievalCandidate, RetrievalScope


class PgvectorRetriever:
    provider_id = "pgvector_cosine"

    def __init__(self, *, model_name: str = "intfloat/multilingual-e5-small") -> None:
        if not model_name.strip():
            raise ValueError("model_name must not be empty.")
        self.model_name = model_name.strip()

    def search(
        self,
        session: Session,
        *,
        query_vector: Sequence[float],
        scope: RetrievalScope,
        top_k: int,
    ) -> tuple[RetrievalCandidate, ...]:
        if isinstance(top_k, bool) or top_k < 1:
            raise ValueError("top_k must be positive.")
        if isinstance(query_vector, (str, bytes)) or len(query_vector) != 384:
            raise ValueError("query_vector must contain exactly 384 values.")
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float)) for value in query_vector
        ):
            raise ValueError("query_vector values must be numeric.")
        vector = [float(value) for value in query_vector]
        if any(value != value or value in (float("inf"), float("-inf")) for value in vector):
            raise ValueError("query_vector values must be finite.")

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

        distance = ChunkEmbedding.embedding.cosine_distance(vector)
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
                distance.label("distance"),
            )
            .select_from(ChunkEmbedding)
            .join(Chunk, Chunk.id == ChunkEmbedding.chunk_id)
            .join(SourceDocument, SourceDocument.id == Chunk.source_document_id)
            .join(RegulationVersion, RegulationVersion.id == SourceDocument.regulation_version_id)
            .join(Regulation, Regulation.id == RegulationVersion.regulation_id)
            .join(Institution, Institution.id == Regulation.institution_id)
            .join(StudyProgram, StudyProgram.institution_id == Institution.id)
            .where(
                ChunkEmbedding.model_name == self.model_name,
                ChunkEmbedding.dimensions == 384,
                StudyProgram.id == scope.study_program_id,
                StudyProgram.is_active.is_(True),
                Institution.id == scope.institution_id,
                Institution.is_active.is_(True),
                applicability,
                Regulation.visibility.in_(scope.permitted_visibilities),
                version_predicate,
                eligibility,
            )
            .order_by(distance.asc(), Chunk.id.asc())
            .limit(top_k)
        )
        rows = session.execute(stmt).all()
        candidates: list[RetrievalCandidate] = []
        for rank, row in enumerate(rows, start=1):
            distance_value = float(row.distance)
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
                    score=-distance_value,
                    rank=rank,
                    provider=self.provider_id,
                    model_name=self.model_name,
                )
            )
        return tuple(candidates)
