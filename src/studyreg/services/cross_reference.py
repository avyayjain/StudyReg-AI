"""Service layer for extracting, resolving, and persisting legal cross-references."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from studyreg.crossref import (
    CrossReferenceExtractor,
    CrossReferenceResolver,
    ExtractedCrossReference,
)
from studyreg.ingestion.reconstruction import ReconstructedDocument
from studyreg.repositories.cross_reference import CrossReferenceRepository


class CrossReferenceService:
    """Coordinates cross-reference extraction, same-institution resolution, and persistence."""

    def __init__(
        self,
        *,
        extractor: CrossReferenceExtractor | None = None,
        resolver: CrossReferenceResolver | None = None,
        repository: CrossReferenceRepository | None = None,
    ) -> None:
        self._extractor = extractor or CrossReferenceExtractor()
        self._resolver = resolver or CrossReferenceResolver()
        self._repo = repository or CrossReferenceRepository()

    def extract_and_resolve(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        reconstructed: ReconstructedDocument,
        source_document_id: uuid.UUID,
        source_regulation_id: uuid.UUID,
        source_regulation_version_id: uuid.UUID,
        persist: bool = True,
    ) -> list[ExtractedCrossReference]:
        raw_refs = self._extractor.extract_from_reconstructed(
            reconstructed,
            source_document_id=source_document_id,
            source_regulation_id=source_regulation_id,
            source_regulation_version_id=source_regulation_version_id,
        )
        resolved = self._resolver.resolve(
            session,
            institution_id=institution_id,
            references=raw_refs,
        )
        if persist and resolved:
            self._repo.upsert_references(
                session,
                institution_id=institution_id,
                references=resolved,
            )
        return resolved
