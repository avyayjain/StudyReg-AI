"""Repository for SourceDocument persistence and status updates."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import DocumentPage, ProcessingStatus, SourceDocument
from studyreg.repositories.exceptions import (
    RecordNotFoundError,
    raise_translated_integrity_error,
)

_SENTINEL = object()


class SourceDocumentRepository:
    """Parameterized persistence operations for `studyreg.source_documents`."""

    def create(self, session: Session, document: SourceDocument) -> SourceDocument:
        """Persist a SourceDocument inside the caller's transaction (`flush()` only)."""
        try:
            session.add(document)
            session.flush()
            session.refresh(document)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="SourceDocument creation")
        return document

    def get_by_id(
        self,
        session: Session,
        source_document_id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> SourceDocument | None:
        """Fetch a SourceDocument by primary key, or None."""
        stmt = select(SourceDocument).where(SourceDocument.id == source_document_id)
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def get_by_id_or_raise(
        self,
        session: Session,
        source_document_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> SourceDocument:
        """Fetch a SourceDocument by ID or raise RecordNotFoundError."""
        doc = self.get_by_id(session, source_document_id, for_update=for_update)
        if doc is None:
            raise RecordNotFoundError(
                f"SourceDocument {source_document_id} was not found.",
                error_code="SOURCE_DOCUMENT_NOT_FOUND",
            )
        return doc

    def get_by_storage_key(self, session: Session, storage_key: str) -> SourceDocument | None:
        """Fetch a SourceDocument by unique `storage_key`, or None."""
        stmt = select(SourceDocument).where(SourceDocument.storage_key == storage_key)
        return session.scalar(stmt)

    def get_by_version_and_checksum(
        self,
        session: Session,
        regulation_version_id: uuid.UUID,
        sha256_checksum: str,
    ) -> SourceDocument | None:
        """Fetch a SourceDocument matching `(regulation_version_id, sha256_checksum)`."""
        stmt = select(SourceDocument).where(
            SourceDocument.regulation_version_id == regulation_version_id,
            SourceDocument.sha256_checksum == sha256_checksum.strip().lower(),
        )
        return session.scalar(stmt)

    def update_processing_status(
        self,
        session: Session,
        source_document_id: uuid.UUID,
        *,
        processing_status: ProcessingStatus | str,
        expected_statuses: Sequence[ProcessingStatus | str] | None = None,
        page_count: int | None = None,
    ) -> SourceDocument | None:
        """Conditionally update processing status and optional page_count without committing."""
        target_status = ProcessingStatus(processing_status).value
        predicates = [SourceDocument.id == source_document_id]
        if expected_statuses is not None:
            normalized = tuple(ProcessingStatus(status).value for status in expected_statuses)
            predicates.append(SourceDocument.processing_status.in_(normalized))

        values: dict[str, object] = {
            "processing_status": target_status,
            "updated_at": func.now(),
        }
        if page_count is not None:
            values["page_count"] = page_count

        stmt = update(SourceDocument).where(*predicates).values(**values)
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="SourceDocument status update")

        if result.rowcount != 1:
            return None

        updated = self.get_by_id(session, source_document_id, populate_existing=True)
        assert updated is not None
        return updated

    def update_committed_state(
        self,
        session: Session,
        source_document_id: uuid.UUID,
        *,
        processing_status: ProcessingStatus | str,
        active_ingestion_job_id: uuid.UUID,
        last_committed_status: ProcessingStatus | str,
        active_preview_generation: str,
        expected_statuses: Sequence[ProcessingStatus | str] | None = None,
        page_count: int | None = None,
    ) -> SourceDocument | None:
        """Atomically update committed document pointers and status without committing."""
        target_status = ProcessingStatus(processing_status).value
        committed_status = ProcessingStatus(last_committed_status).value
        predicates = [SourceDocument.id == source_document_id]
        if expected_statuses is not None:
            normalized = tuple(ProcessingStatus(status).value for status in expected_statuses)
            predicates.append(SourceDocument.processing_status.in_(normalized))

        values: dict[str, object] = {
            "processing_status": target_status,
            "active_ingestion_job_id": active_ingestion_job_id,
            "last_committed_status": committed_status,
            "active_preview_generation": active_preview_generation,
            "updated_at": func.now(),
        }
        if page_count is not None:
            values["page_count"] = page_count

        stmt = update(SourceDocument).where(*predicates).values(**values)
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(
                exc,
                context="SourceDocument committed state update",
            )

        if result.rowcount != 1:
            return None

        updated = self.get_by_id(session, source_document_id, populate_existing=True)
        assert updated is not None
        return updated

    def list_committed_documents(
        self,
        session: Session,
        *,
        after_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> list[SourceDocument]:
        """Return committed SourceDocuments (`active_preview_generation IS NOT NULL`) by ID."""
        stmt = select(SourceDocument).where(SourceDocument.active_preview_generation.is_not(None))
        if after_id is not None:
            stmt = stmt.where(SourceDocument.id > after_id)
        stmt = stmt.order_by(SourceDocument.id.asc()).limit(limit)
        return list(session.scalars(stmt).all())

    def list_pages(
        self,
        session: Session,
        source_document_id: uuid.UUID,
    ) -> list[DocumentPage]:
        """Return ordered DocumentPage records for `source_document_id`."""
        stmt = (
            select(DocumentPage)
            .where(DocumentPage.source_document_id == source_document_id)
            .order_by(DocumentPage.page_number.asc())
        )
        return list(session.scalars(stmt).all())
