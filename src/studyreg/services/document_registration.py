"""Transaction A atomic upload registration service."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from studyreg.models import (
    AuditOutcome,
    DocumentType,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    ProcessingStatus,
    SecurityAuditLog,
    SourceDocument,
    UploadIntent,
)
from studyreg.models.validators import validate_sha256_checksum, validate_storage_key
from studyreg.repositories import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    IngestionJobRepository,
    RepositoryError,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.services.exceptions import (
    DuplicateRegistrationError,
    EntityNotFoundError,
    RegistrationIntegrityError,
)
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.security_audit import AuditActorContext, SecurityAuditService
from studyreg.services.upload_intent_service import UploadIntentLifecycleService


@dataclass(frozen=True, slots=True)
class TransactionAResult:
    """Entities created or transitioned inside Transaction A registration."""

    upload_intent: UploadIntent
    source_document: SourceDocument
    ingestion_job: IngestionJob
    file_validation_event: IngestionEvent
    security_audit_log: SecurityAuditLog | None = None


class DocumentRegistrationService:
    """Performs Transaction A DB registration without committing or deleting files."""

    def __init__(
        self,
        *,
        intent_repo: UploadIntentRepository | None = None,
        document_repo: SourceDocumentRepository | None = None,
        job_repo: IngestionJobRepository | None = None,
        intent_service: UploadIntentLifecycleService | None = None,
        audit_service: IngestionEventAuditService | None = None,
        security_audit_service: SecurityAuditService | None = None,
    ) -> None:
        self._intent_repo = intent_repo or UploadIntentRepository()
        self._document_repo = document_repo or SourceDocumentRepository()
        self._job_repo = job_repo or IngestionJobRepository()
        self._intent_service = intent_service or UploadIntentLifecycleService(
            intent_repo=self._intent_repo,
            document_repo=self._document_repo,
        )
        self._audit_service = audit_service or IngestionEventAuditService()
        self._security_audit_service = security_audit_service or SecurityAuditService()

    def register_uploaded_document(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        expected_worker_id: str,
        regulation_version_id: uuid.UUID,
        language: str,
        document_type: DocumentType | str,
        original_filename: str,
        storage_key: str,
        sha256_checksum: str,
        page_count: int | None = None,
        event_message: str = "Uploaded PDF validated and registered.",
        event_metadata: dict[str, Any] | None = None,
        audit_actor: AuditActorContext | None = None,
        audit_institution_id: uuid.UUID | None = None,
        audit_study_program_id: uuid.UUID | None = None,
        audit_regulation_id: uuid.UUID | None = None,
        audit_applicability_scope: str | None = None,
        audit_size_bytes: int | None = None,
    ) -> TransactionAResult:
        """Atomically execute Transaction A inside the caller's database transaction.

        Steps:
        1. Verify UploadIntent matches expected regulation version, storage key, and SHA-256.
        2. Conditionally transition UploadIntent `'promoting' -> 'registered'` requiring active
           owner/lease match (`rowcount == 1`), releasing worker/lease fields.
        3. Insert `SourceDocument(processing_status='pending')`.
        4. Insert initial `IngestionJob(attempt_number=1, status='pending')`.
        5. Append `IngestionEvent(FILE_VALIDATION, SUCCEEDED)`.

        Never calls `session.commit()` or `session.rollback()`, and never performs
        filesystem operations or deletes permanent files.
        """
        try:
            validated_key = validate_storage_key(storage_key)
            validated_sha = validate_sha256_checksum(sha256_checksum)
        except ValueError as exc:
            raise RegistrationIntegrityError(str(exc)) from exc

        intent = self._intent_repo.get_by_id(session, upload_id, populate_existing=True)
        if intent is None:
            raise EntityNotFoundError(
                f"UploadIntent {upload_id} was not found.",
                error_code="UPLOAD_INTENT_NOT_FOUND",
            )

        if intent.regulation_version_id != regulation_version_id:
            raise RegistrationIntegrityError(
                "Registration regulation_version_id does not match UploadIntent.",
                error_code="INTENT_VERSION_MISMATCH",
            )
        if intent.target_storage_key != validated_key:
            raise RegistrationIntegrityError(
                "Registration storage_key does not match UploadIntent target_storage_key.",
                error_code="INTENT_STORAGE_KEY_MISMATCH",
            )
        if intent.expected_sha256 != validated_sha:
            raise RegistrationIntegrityError(
                "Registration sha256_checksum does not match UploadIntent expected_sha256.",
                error_code="INTENT_CHECKSUM_MISMATCH",
            )

        registered_intent = self._intent_service.mark_registered(
            session,
            upload_id=upload_id,
            worker_id=expected_worker_id,
        )

        try:
            source_doc = SourceDocument(
                id=registered_intent.source_document_id,
                regulation_version_id=regulation_version_id,
                language=language,
                document_type=DocumentType(document_type),
                original_filename=original_filename,
                storage_key=validated_key,
                sha256_checksum=validated_sha,
                page_count=page_count,
                processing_status=ProcessingStatus.PENDING,
            )
        except ValueError as exc:
            raise RegistrationIntegrityError(str(exc)) from exc

        try:
            persisted_doc = self._document_repo.create(session, source_doc)
        except DuplicateRecordError as exc:
            conflict_reason = "duplicate_record"
            if exc.constraint_name == "uq_source_documents_version_checksum":
                conflict_reason = "duplicate_version_checksum"
            elif exc.constraint_name == "uq_source_documents_storage_key":
                conflict_reason = "duplicate_storage_key"
            raise DuplicateRegistrationError(
                str(exc),
                conflict_reason=conflict_reason,
                constraint_name=exc.constraint_name,
            ) from exc
        except (ForeignKeyViolationError, ConstraintViolationError, RepositoryError) as exc:
            raise RegistrationIntegrityError(str(exc), error_code=exc.error_code) from exc

        try:
            job = IngestionJob(
                source_document_id=persisted_doc.id,
                job_type=IngestionJobType.INITIAL_INGESTION,
                attempt_number=1,
                status=IngestionJobStatus.PENDING,
            )
            persisted_job = self._job_repo.create(session, job)
        except DuplicateRecordError as exc:
            raise DuplicateRegistrationError(
                str(exc),
                conflict_reason="duplicate_ingestion_job",
                constraint_name=exc.constraint_name,
            ) from exc
        except (ForeignKeyViolationError, ConstraintViolationError, RepositoryError) as exc:
            raise RegistrationIntegrityError(str(exc), error_code=exc.error_code) from exc

        metadata = {"storage_key": validated_key}
        if event_metadata:
            metadata.update(event_metadata)

        persisted_event = self._audit_service.record_event(
            session,
            ingestion_job_id=persisted_job.id,
            event_type=IngestionEventType.FILE_VALIDATION,
            event_status=IngestionEventStatus.SUCCEEDED,
            message=event_message,
            event_metadata=metadata,
        )

        security_audit_log: SecurityAuditLog | None = None
        if audit_actor is not None:
            sec_meta: dict[str, Any] = {
                "regulation_version_id": regulation_version_id,
                "source_document_id": persisted_doc.id,
                "ingestion_job_id": persisted_job.id,
                "document_type": persisted_doc.document_type,
                "language": persisted_doc.language,
                "sha256_checksum": persisted_doc.sha256_checksum,
            }
            if audit_regulation_id is not None:
                sec_meta["regulation_id"] = audit_regulation_id
            if audit_applicability_scope is not None:
                sec_meta["applicability_scope"] = audit_applicability_scope
            if audit_size_bytes is not None:
                sec_meta["size_bytes"] = audit_size_bytes

            security_audit_log = self._security_audit_service.record_event(
                session,
                actor=audit_actor,
                action="document.uploaded",
                resource_type="source_document",
                resource_id=persisted_doc.id,
                institution_id=audit_institution_id,
                study_program_id=audit_study_program_id,
                outcome=AuditOutcome.SUCCEEDED,
                metadata=sec_meta,
            )

        return TransactionAResult(
            upload_intent=registered_intent,
            source_document=persisted_doc,
            ingestion_job=persisted_job,
            file_validation_event=persisted_event,
            security_audit_log=security_audit_log,
        )
