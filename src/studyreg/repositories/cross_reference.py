"""Repository for typed, institution-scoped legal cross-reference records."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from studyreg.crossref.schemas import ExtractedCrossReference
from studyreg.models import RegulationCrossReference


class CrossReferenceRepository:
    """Persists and queries typed cross-reference edges within institution boundaries."""

    def upsert_references(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        references: list[ExtractedCrossReference],
    ) -> int:
        if not references:
            return 0
        rows = [
            {
                "institution_id": institution_id,
                "source_document_id": ref.source_document_id,
                "source_regulation_id": ref.source_regulation_id,
                "source_regulation_version_id": ref.source_regulation_version_id,
                "source_page_number": ref.source_page_number,
                "source_section_id": ref.source_section_id,
                "source_paragraph_id": ref.source_paragraph_id,
                "referenced_text": ref.referenced_text[:500],
                "normalized_ref_type": ref.normalized_ref_type,
                "normalized_identifier": ref.normalized_identifier[:256],
                "relationship_type": ref.relationship_type,
                "extraction_method": ref.extraction_method,
                "confidence": ref.confidence,
                "resolution_status": ref.resolution_status,
                "review_status": ref.review_status,
                "target_regulation_id": ref.target_regulation_id,
                "target_regulation_version_id": ref.target_regulation_version_id,
                "target_section_id": ref.target_section_id,
                "candidate_target_ids": [str(cid) for cid in ref.candidate_target_ids]
                if ref.candidate_target_ids
                else None,
            }
            for ref in references
        ]
        stmt = pg_insert(RegulationCrossReference).values(rows)
        stmt = stmt.on_conflict_do_nothing(constraint="uq_cross_ref_dedup")
        result = session.execute(stmt)
        return int(result.rowcount or 0)

    def list_for_source_version(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        source_regulation_version_id: uuid.UUID,
    ) -> list[RegulationCrossReference]:
        return list(
            session.scalars(
                select(RegulationCrossReference)
                .where(
                    RegulationCrossReference.institution_id == institution_id,
                    RegulationCrossReference.source_regulation_version_id
                    == source_regulation_version_id,
                )
                .order_by(
                    RegulationCrossReference.source_page_number.asc(),
                    RegulationCrossReference.id.asc(),
                )
            ).all()
        )

    def list_unresolved_for_institution(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
    ) -> list[RegulationCrossReference]:
        return list(
            session.scalars(
                select(RegulationCrossReference)
                .where(
                    RegulationCrossReference.institution_id == institution_id,
                    RegulationCrossReference.resolution_status.in_(("unresolved", "ambiguous")),
                )
                .order_by(RegulationCrossReference.created_at.desc())
            ).all()
        )
