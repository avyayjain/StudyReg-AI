"""Unit tests for Stage 2B repositories, state machines, and transaction discipline."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation
from sqlalchemy.exc import IntegrityError

from studyreg.models import (
    DocumentType,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    RegulationVersion,
    SourceDocument,
    UploadIntent,
    UploadIntentStatus,
)
from studyreg.repositories import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    IngestionEventRepository,
    IngestionJobRepository,
    RegulationVersionRepository,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.repositories.exceptions import raise_translated_integrity_error
from studyreg.services import (
    ALLOWED_UPLOAD_INTENT_TRANSITIONS,
    DocumentRegistrationService,
    EntityNotFoundError,
    IngestionEventAuditService,
    InvalidStateTransitionError,
    RegistrationIntegrityError,
    UploadIntentLifecycleService,
    validate_upload_intent_transition,
)

pytestmark = pytest.mark.unit


def _make_integrity_error(orig_exc: Exception) -> IntegrityError:
    return IntegrityError("INSERT ...", {}, orig_exc)


def test_repositories_never_commit_or_rollback_and_audit_is_append_only() -> None:
    """Repositories participate in caller sessions without calling commit() or rollback()."""
    mock_session = MagicMock()
    mock_session.scalar.return_value = None
    mock_session.scalars.return_value.all.return_value = []

    ver_repo = RegulationVersionRepository()
    intent_repo = UploadIntentRepository()
    doc_repo = SourceDocumentRepository()
    job_repo = IngestionJobRepository()
    evt_repo = IngestionEventRepository()

    assert ver_repo.get_by_id(mock_session, uuid.uuid4()) is None
    assert intent_repo.get_by_id(mock_session, uuid.uuid4()) is None
    assert doc_repo.get_by_storage_key(mock_session, "documents/v1/doc.pdf") is None
    assert job_repo.list_for_document(mock_session, uuid.uuid4()) == []
    assert evt_repo.list_for_job(mock_session, uuid.uuid4()) == []

    now = datetime.now(UTC)
    intent = UploadIntent(
        regulation_version_id=uuid.uuid4(),
        source_document_id=uuid.uuid4(),
        target_storage_key="documents/v1/a.pdf",
        expected_sha256="a" * 64,
        status=UploadIntentStatus.PROMOTING,
        worker_id="w1",
        lease_expires_at=now + timedelta(minutes=5),
    )
    intent_repo.create(mock_session, intent)
    mock_session.add.assert_called()
    mock_session.flush.assert_called()
    mock_session.commit.assert_not_called()
    mock_session.rollback.assert_not_called()

    # Verify append-only boundary on both event repository and audit service.
    for obj in (evt_repo, IngestionEventAuditService(evt_repo)):
        assert not hasattr(obj, "update")
        assert not hasattr(obj, "delete")
        assert not hasattr(obj, "remove")


def test_upload_intent_transition_matrix_permits_and_forbids_all_pairs() -> None:
    """Exhaustively check every UploadIntent status transition pair."""
    all_statuses = list(UploadIntentStatus)
    for src in all_statuses:
        expected_allowed = ALLOWED_UPLOAD_INTENT_TRANSITIONS[src]
        for dst in all_statuses:
            if dst in expected_allowed:
                assert validate_upload_intent_transition(src, dst) == dst
            else:
                with pytest.raises(InvalidStateTransitionError):
                    validate_upload_intent_transition(src, dst)

    with pytest.raises(InvalidStateTransitionError):
        validate_upload_intent_transition("promoting", "nonexistent_status")


def test_integrity_error_translation_preserves_constraint_without_leaking_sql() -> None:
    """SQLSTATE 23505/23503/23514 translate to typed RepositoryError subclasses."""
    dup_orig = UniqueViolation("DETAIL: Key (sha)=(secret) already exists.")
    with pytest.raises(DuplicateRecordError):
        raise_translated_integrity_error(_make_integrity_error(dup_orig), context="unit test")

    fk_orig = ForeignKeyViolation("violates foreign key constraint")
    with pytest.raises(ForeignKeyViolationError):
        raise_translated_integrity_error(_make_integrity_error(fk_orig), context="unit test")

    chk_orig = CheckViolation("violates check constraint")
    with pytest.raises(ConstraintViolationError):
        raise_translated_integrity_error(_make_integrity_error(chk_orig), context="unit test")


def test_document_registration_validates_intent_invariants_before_mutation() -> None:
    """Transaction A service rejects missing intents or mismatched metadata before registering."""
    mock_session = MagicMock()
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    upload_id = uuid.uuid4()
    now = datetime.now(UTC)
    intent = UploadIntent(
        id=upload_id,
        regulation_version_id=ver_id,
        source_document_id=doc_id,
        target_storage_key=f"documents/{ver_id}/{doc_id}.pdf",
        expected_sha256="b" * 64,
        status=UploadIntentStatus.PROMOTING,
        worker_id="worker-1",
        lease_expires_at=now + timedelta(minutes=5),
    )

    intent_repo = MagicMock(spec=UploadIntentRepository)
    service = DocumentRegistrationService(intent_repo=intent_repo)

    # Missing UploadIntent
    intent_repo.get_by_id.return_value = None
    with pytest.raises(EntityNotFoundError):
        service.register_uploaded_document(
            mock_session,
            upload_id=upload_id,
            expected_worker_id="worker-1",
            regulation_version_id=ver_id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=f"documents/{ver_id}/{doc_id}.pdf",
            sha256_checksum="b" * 64,
        )

    # Mismatched storage_key, regulation_version_id, and checksum rejected
    intent_repo.get_by_id.return_value = intent
    with pytest.raises(RegistrationIntegrityError, match="regulation_version_id"):
        service.register_uploaded_document(
            mock_session,
            upload_id=upload_id,
            expected_worker_id="worker-1",
            regulation_version_id=uuid.uuid4(),
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=intent.target_storage_key,
            sha256_checksum="b" * 64,
        )

    with pytest.raises(RegistrationIntegrityError, match="storage_key"):
        service.register_uploaded_document(
            mock_session,
            upload_id=upload_id,
            expected_worker_id="worker-1",
            regulation_version_id=ver_id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key="documents/other/key.pdf",
            sha256_checksum="b" * 64,
        )

    with pytest.raises(RegistrationIntegrityError, match="sha256_checksum"):
        service.register_uploaded_document(
            mock_session,
            upload_id=upload_id,
            expected_worker_id="worker-1",
            regulation_version_id=ver_id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=intent.target_storage_key,
            sha256_checksum="c" * 64,
        )
    mock_session.commit.assert_not_called()


def test_audit_service_sanitizes_event_message_and_metadata() -> None:
    """IngestionEventAuditService scrubs secrets/PII/paths via existing validators."""
    appended: list[IngestionEvent] = []

    class _RecordingRepo(IngestionEventRepository):
        def append(self, session: object, event: IngestionEvent) -> IngestionEvent:
            appended.append(event)
            return event

    audit = IngestionEventAuditService(_RecordingRepo())
    evt = audit.record_event(
        MagicMock(),
        ingestion_job_id=uuid.uuid4(),
        event_type=IngestionEventType.FILE_VALIDATION,
        event_status=IngestionEventStatus.WARNING,
        message="Failed for postgresql://studyreg_app:SecretPw@localhost/studyreg_ai user@uni.de",
        event_metadata={
            "file_path": r"C:\Users\secret\upload.pdf",
            "password": "leaked",
            "page": 3,
        },
    )
    assert len(appended) == 1
    assert "SecretPw" not in (evt.message or "")
    assert "user@uni.de" not in (evt.message or "")
    assert evt.event_metadata is not None
    assert evt.event_metadata["file_path"] == "***"
    assert evt.event_metadata["password"] == "***"
    assert evt.event_metadata["page"] == 3


def test_entities_compile_clean_for_repository_models() -> None:
    """Smoke check imported model types used across repository signatures."""
    assert SourceDocument.__tablename__ == "source_documents"
    assert IngestionJob.__tablename__ == "ingestion_jobs"
    assert RegulationVersion.__tablename__ == "regulation_versions"


def test_reconcile_rejects_storage_key_fallback_with_mismatched_identity() -> None:
    """Unit check: storage-key fallback still enforces all four identity fields."""
    mock_session = MagicMock()
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    upload_id = uuid.uuid4()
    now = datetime.now(UTC)

    intent = UploadIntent(
        id=upload_id,
        regulation_version_id=ver_id,
        source_document_id=doc_id,
        target_storage_key=f"documents/{ver_id}/{doc_id}.pdf",
        expected_sha256="a" * 64,
        status=UploadIntentStatus.CLEANUP_PENDING,
        worker_id="reconciler-1",
        lease_expires_at=now + timedelta(minutes=5),
    )
    wrong_id_doc = SourceDocument(
        id=uuid.uuid4(),
        regulation_version_id=ver_id,
        language="de",
        document_type=DocumentType.ORIGINAL,
        original_filename="other.pdf",
        storage_key=intent.target_storage_key,
        sha256_checksum=intent.expected_sha256,
    )

    intent_repo = MagicMock(spec=UploadIntentRepository)
    doc_repo = MagicMock(spec=SourceDocumentRepository)
    intent_repo.get_by_id_or_raise.return_value = intent
    doc_repo.get_by_id.return_value = None
    doc_repo.get_by_storage_key.return_value = wrong_id_doc

    svc = UploadIntentLifecycleService(intent_repo=intent_repo, document_repo=doc_repo)
    with pytest.raises(RegistrationIntegrityError, match="identity") as exc_info:
        svc.reconcile_registered_from_existing_document(mock_session, upload_id=upload_id)

    assert exc_info.value.error_code == "RECONCILIATION_DOCUMENT_IDENTITY_MISMATCH"
    intent_repo.conditional_transition.assert_not_called()
    mock_session.commit.assert_not_called()
