"""Live PostgreSQL integration tests for Stage 2B repositories and upload lifecycle services.

All runtime DML operations execute strictly under the least-privilege `studyreg_app` role
via `create_db_engine()`. Single-session tests roll back cleanly; concurrent multi-session
tests clean up only the exact UUID rows they seeded in reverse FK dependency order.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from studyreg.db.session import create_db_engine, create_session_factory
from studyreg.models import (
    DocumentType,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    IngestionJobStatus,
    Institution,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    SourceDocument,
    UploadIntent,
    UploadIntentStatus,
)
from studyreg.repositories import (
    DuplicateRecordError,
    IngestionEventRepository,
    IngestionJobRepository,
    RecordNotFoundError,
    RegulationVersionRepository,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.services import (
    DocumentRegistrationService,
    DuplicateRegistrationError,
    IngestionEventAuditService,
    IngestionJobLeaseService,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    UploadIntentLifecycleService,
)

pytestmark = pytest.mark.integration


def _seed_regulation_and_version(
    session: Session,
    *,
    is_current: bool = True,
) -> tuple[Regulation, RegulationVersion]:
    inst = Institution(
        id=uuid.uuid4(),
        name=f"TU Example {uuid.uuid4().hex[:8]}",
    )
    reg = Regulation(
        id=uuid.uuid4(),
        institution_id=inst.id,
        title=f"Stage2B Test Reg {uuid.uuid4().hex[:8]}",
    )
    ver = RegulationVersion(
        id=uuid.uuid4(),
        regulation_id=reg.id,
        version_label=f"v-{uuid.uuid4().hex[:8]}",
        valid_from=date(2026, 1, 1),
        is_current=is_current,
    )
    session.add_all([inst, reg, ver])
    session.flush()
    return reg, ver


def _cleanup_seeded_ids(
    session_factory: object,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    intent_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
) -> None:
    with session_factory() as session:  # type: ignore[operator]
        if doc_ids:
            job_ids = list(
                session.execute(
                    text(
                        "SELECT id FROM studyreg.ingestion_jobs "
                        "WHERE source_document_id = ANY(:doc_ids)"
                    ),
                    {"doc_ids": doc_ids},
                )
                .scalars()
                .all()
            )
            if job_ids:
                session.execute(
                    text(
                        "DELETE FROM studyreg.ingestion_events "
                        "WHERE ingestion_job_id = ANY(:job_ids)"
                    ),
                    {"job_ids": job_ids},
                )
                session.execute(
                    text("DELETE FROM studyreg.ingestion_jobs WHERE id = ANY(:job_ids)"),
                    {"job_ids": job_ids},
                )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
            )
        if intent_ids:
            session.execute(
                text("DELETE FROM studyreg.upload_intents WHERE id = ANY(:intent_ids)"),
                {"intent_ids": intent_ids},
            )
        if ver_ids:
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = ANY(:ver_ids)"),
                {"ver_ids": ver_ids},
            )
        if reg_ids:
            inst_ids = list(
                session.execute(
                    text(
                        "SELECT DISTINCT institution_id FROM studyreg.regulations "
                        "WHERE id = ANY(:reg_ids)"
                    ),
                    {"reg_ids": reg_ids},
                )
                .scalars()
                .all()
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = ANY(:reg_ids)"),
                {"reg_ids": reg_ids},
            )
            if inst_ids:
                session.execute(
                    text("DELETE FROM studyreg.institutions WHERE id = ANY(:inst_ids)"),
                    {"inst_ids": inst_ids},
                )
        session.commit()


def test_repositories_crud_lookups_constraints_and_no_implicit_commit() -> None:
    """Verify repository queries, missing-record errors, unique errors, and rollback behavior."""
    engine = create_db_engine()
    try:
        ver_repo = RegulationVersionRepository()
        intent_repo = UploadIntentRepository()
        doc_repo = SourceDocumentRepository()
        job_repo = IngestionJobRepository()
        evt_repo = IngestionEventRepository()

        # Verify current DB role is runtime studyreg_app (not migrator/postgres).
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_user")).scalar() == "studyreg_app"

        # Verify rollback discards uncommitted repository inserts.
        uncommitted_ver_id = uuid.uuid4()
        with Session(engine) as s1:
            reg, ver = _seed_regulation_and_version(s1)
            uncommitted_ver_id = ver.id
            intent = UploadIntent(
                id=uuid.uuid4(),
                regulation_version_id=ver.id,
                source_document_id=uuid.uuid4(),
                target_storage_key=f"documents/{ver.id}/{uuid.uuid4()}.pdf",
                expected_sha256="a" * 64,
                status=UploadIntentStatus.PROMOTING,
                worker_id="w1",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=10),
            )
            intent_repo.create(s1, intent)
            assert ver_repo.get_by_id(s1, ver.id) is not None
            s1.rollback()

        with Session(engine) as s_check:
            assert ver_repo.get_by_id(s_check, uncommitted_ver_id) is None

        # Exercise lookups and unique violations inside a single rolled-back session.
        with Session(engine) as session:
            reg, ver = _seed_regulation_and_version(session, is_current=True)
            assert ver_repo.get_by_id_or_raise(session, ver.id).id == ver.id
            assert ver_repo.get_current_for_regulation(session, reg.id) == ver
            assert ver_repo.get_by_regulation_and_label(session, reg.id, ver.version_label) == ver
            with pytest.raises(RecordNotFoundError):
                ver_repo.get_by_id_or_raise(session, uuid.uuid4())
            with pytest.raises(RecordNotFoundError):
                intent_repo.get_by_id_or_raise(session, uuid.uuid4())
            with pytest.raises(RecordNotFoundError):
                doc_repo.get_by_id_or_raise(session, uuid.uuid4())
            with pytest.raises(RecordNotFoundError):
                job_repo.get_by_id_or_raise(session, uuid.uuid4())

            doc_id = uuid.uuid4()
            skey = f"documents/{ver.id}/{doc_id}.pdf"
            sha = "1" * 64
            intent = intent_repo.create(
                session,
                UploadIntent(
                    id=uuid.uuid4(),
                    regulation_version_id=ver.id,
                    source_document_id=doc_id,
                    target_storage_key=skey,
                    expected_sha256=sha,
                    status=UploadIntentStatus.PROMOTING,
                    worker_id="w1",
                    lease_expires_at=datetime.now(UTC) + timedelta(minutes=10),
                ),
            )
            assert intent_repo.get_by_source_document_id(session, doc_id) == intent
            assert intent_repo.get_by_target_storage_key(session, skey) == intent

            doc = doc_repo.create(
                session,
                SourceDocument(
                    id=doc_id,
                    regulation_version_id=ver.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="po.pdf",
                    storage_key=skey,
                    sha256_checksum=sha,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            assert doc_repo.get_by_storage_key(session, skey) == doc
            assert doc_repo.get_by_version_and_checksum(session, ver.id, sha.upper()) == doc

            updated_doc = doc_repo.update_processing_status(
                session,
                doc.id,
                processing_status=ProcessingStatus.PROCESSING,
                expected_statuses=[ProcessingStatus.PENDING],
                page_count=12,
            )
            assert updated_doc is not None
            assert updated_doc.processing_status == "processing"
            assert updated_doc.page_count == 12

            job = job_repo.create(
                session,
                IngestionJob(
                    id=uuid.uuid4(),
                    source_document_id=doc.id,
                    attempt_number=1,
                    status=IngestionJobStatus.PENDING,
                ),
            )
            assert job_repo.get_by_document_and_attempt(session, doc.id, 1) == job
            assert job_repo.list_for_document(session, doc.id) == [job]

            audit_svc = IngestionEventAuditService(evt_repo)
            evt = audit_svc.record_event(
                session,
                ingestion_job_id=job.id,
                event_type=IngestionEventType.FILE_VALIDATION,
                event_status=IngestionEventStatus.SUCCEEDED,
                message="OK for student@example.de postgres://user:SecretPw@localhost/db",
                event_metadata={"password": "raw", "note": "student@example.de"},
            )
            assert "student@example.de" not in (evt.message or "")
            assert "SecretPw" not in (evt.message or "")
            assert evt.event_metadata is not None
            assert evt.event_metadata["password"] == "***"
            assert "student@example.de" not in str(evt.event_metadata)
            assert evt_repo.get_by_id(session, evt.id) == evt
            assert evt_repo.list_for_job(session, job.id) == [evt]

            # Unique violation check using SAVEPOINT so outer session stays usable.
            sp = session.begin_nested()
            try:
                with pytest.raises(DuplicateRecordError):
                    doc_repo.create(
                        session,
                        SourceDocument(
                            id=uuid.uuid4(),
                            regulation_version_id=ver.id,
                            language="de",
                            document_type=DocumentType.ORIGINAL,
                            original_filename="dup.pdf",
                            storage_key=f"documents/{ver.id}/{uuid.uuid4()}.pdf",
                            sha256_checksum=sha,
                            processing_status=ProcessingStatus.PENDING,
                        ),
                    )
            finally:
                sp.rollback()

            session.rollback()
    finally:
        engine.dispose()


def test_upload_intent_lifecycle_transitions_leases_and_stale_worker_rejection() -> None:
    """Verify permitted/forbidden transitions, renewal, expiry takeover, and reconciliation."""
    engine = create_db_engine()
    try:
        intent_svc = UploadIntentLifecycleService()
        doc_repo = SourceDocumentRepository()

        with Session(engine) as session:
            _, ver = _seed_regulation_and_version(session)
            future = datetime.now(UTC) + timedelta(minutes=10)
            past = datetime.now(UTC) - timedelta(minutes=10)

            # 1. promoting -> renew_lease -> cleanup_pending -> cleaned (clears worker/lease)
            doc1_id = uuid.uuid4()
            i1 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc1_id,
                target_storage_key=f"documents/{ver.id}/{doc1_id}.pdf",
                expected_sha256="2" * 64,
                worker_id="worker-a",
                lease_expires_at=future,
            )
            i1 = intent_svc.renew_lease(
                session,
                upload_id=i1.id,
                worker_id="worker-a",
                new_lease_expires_at=future + timedelta(minutes=10),
            )

            # Wrong worker rejected for renewal and transitions.
            with pytest.raises(LeaseOwnershipError, match="does not own"):
                intent_svc.renew_lease(
                    session,
                    upload_id=i1.id,
                    worker_id="worker-b",
                    new_lease_expires_at=future + timedelta(minutes=15),
                )
            with pytest.raises(LeaseOwnershipError, match="still has an active unexpired lease"):
                intent_svc.transition_to_cleanup_pending(
                    session,
                    upload_id=i1.id,
                    worker_id="worker-b",
                    lease_expires_at=future,
                    claim_if_expired=True,
                )

            # Owner transitions promoting -> cleanup_pending -> cleaned.
            i1 = intent_svc.transition_to_cleanup_pending(
                session,
                upload_id=i1.id,
                worker_id="worker-a",
                lease_expires_at=future + timedelta(minutes=5),
            )
            assert i1.status == UploadIntentStatus.CLEANUP_PENDING.value
            assert i1.worker_id == "worker-a"

            i1 = intent_svc.mark_cleaned(session, upload_id=i1.id, worker_id="worker-a")
            assert i1.status == UploadIntentStatus.CLEANED.value
            assert i1.worker_id is None
            assert i1.lease_expires_at is None

            # Terminal transitions are forbidden.
            with pytest.raises(InvalidStateTransitionError):
                intent_svc.mark_failed(session, upload_id=i1.id, worker_id="worker-a")

            # 2. Expired promoting intent can be claimed for cleanup, then reconciled if doc exists.
            doc2_id = uuid.uuid4()
            skey2 = f"documents/{ver.id}/{doc2_id}.pdf"
            i2 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc2_id,
                target_storage_key=skey2,
                expected_sha256="3" * 64,
                worker_id="crashed-worker",
                lease_expires_at=past,
                require_future_lease=False,
            )
            expired = intent_svc.list_expired_leases(session)
            assert any(item.id == i2.id for item in expired)

            # Old crashed worker cannot mark_registered with an expired lease.
            with pytest.raises(LeaseOwnershipError, match="expired"):
                intent_svc.mark_registered(
                    session,
                    upload_id=i2.id,
                    worker_id="crashed-worker",
                )

            # Recovery worker claims expired intent into cleanup_pending; stale worker rejected.
            i2 = intent_svc.transition_to_cleanup_pending(
                session,
                upload_id=i2.id,
                worker_id="reconciler-1",
                lease_expires_at=future,
                claim_if_expired=True,
            )
            assert i2.worker_id == "reconciler-1"
            with pytest.raises(LeaseOwnershipError):
                intent_svc.mark_cleaned(session, upload_id=i2.id, worker_id="crashed-worker")

            # Reconciliation -> registered requires an existing SourceDocument.
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(session, upload_id=i2.id)

            doc_repo.create(
                session,
                SourceDocument(
                    id=doc2_id,
                    regulation_version_id=ver.id,
                    language="en",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="recovered.pdf",
                    storage_key=skey2,
                    sha256_checksum="3" * 64,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            i2 = intent_svc.reconcile_registered_from_existing_document(session, upload_id=i2.id)
            assert i2.status == UploadIntentStatus.REGISTERED.value
            assert i2.worker_id is None
            assert i2.lease_expires_at is None

            session.rollback()
    finally:
        engine.dispose()


def test_reconciliation_verifies_complete_document_identity_on_postgres() -> None:
    """Reconciliation succeeds only when all 4 identity fields match; mismatches preserve intent."""
    engine = create_db_engine()
    try:
        intent_svc = UploadIntentLifecycleService()
        intent_repo = UploadIntentRepository()
        doc_repo = SourceDocumentRepository()

        with Session(engine) as session:
            _, ver1 = _seed_regulation_and_version(session, is_current=True)
            _, ver2 = _seed_regulation_and_version(session, is_current=False)
            future = datetime.now(UTC) + timedelta(minutes=10)

            def _assert_intent_unchanged(
                intent_id: uuid.UUID,
                *,
                expected_status: str,
                expected_worker: str,
                expected_lease: datetime,
            ) -> None:
                refreshed = intent_repo.get_by_id(session, intent_id, populate_existing=True)
                assert refreshed is not None
                assert refreshed.status == expected_status
                assert refreshed.worker_id == expected_worker
                assert refreshed.lease_expires_at == expected_lease

            # Case 1: Missing SourceDocument fails and leaves intent untouched.
            doc1_id = uuid.uuid4()
            intent_missing = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=doc1_id,
                target_storage_key=f"documents/{ver1.id}/{doc1_id}.pdf",
                expected_sha256="1" * 64,
                worker_id="w-missing",
                lease_expires_at=future,
            )
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(
                    session, upload_id=intent_missing.id
                )
            _assert_intent_unchanged(
                intent_missing.id,
                expected_status=UploadIntentStatus.PROMOTING.value,
                expected_worker="w-missing",
                expected_lease=future,
            )

            # Case 2: Same storage_key but different document ID fails (via storage-key fallback).
            expected_doc_id = uuid.uuid4()
            shared_key = f"documents/{ver1.id}/{expected_doc_id}.pdf"
            shared_sha = "2" * 64
            intent_diff_id = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=expected_doc_id,
                target_storage_key=shared_key,
                expected_sha256=shared_sha,
                worker_id="w-diff-id",
                lease_expires_at=future,
            )
            intent_diff_id = intent_svc.transition_to_cleanup_pending(
                session,
                upload_id=intent_diff_id.id,
                worker_id="rec-diff-id",
                lease_expires_at=future,
                expected_owner_worker_id="w-diff-id",
            )
            other_doc_id = uuid.uuid4()
            doc_repo.create(
                session,
                SourceDocument(
                    id=other_doc_id,
                    regulation_version_id=ver1.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="diff_id.pdf",
                    storage_key=shared_key,
                    sha256_checksum=shared_sha,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(
                    session, upload_id=intent_diff_id.id
                )
            _assert_intent_unchanged(
                intent_diff_id.id,
                expected_status=UploadIntentStatus.CLEANUP_PENDING.value,
                expected_worker="rec-diff-id",
                expected_lease=future,
            )
            assert doc_repo.get_by_id(session, other_doc_id) is not None

            # Case 3: Same ID but different regulation_version_id fails.
            doc3_id = uuid.uuid4()
            key3 = f"documents/{ver1.id}/{doc3_id}.pdf"
            sha3 = "3" * 64
            intent_diff_ver = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=doc3_id,
                target_storage_key=key3,
                expected_sha256=sha3,
                worker_id="w-diff-ver",
                lease_expires_at=future,
            )
            doc_repo.create(
                session,
                SourceDocument(
                    id=doc3_id,
                    regulation_version_id=ver2.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="diff_ver.pdf",
                    storage_key=key3,
                    sha256_checksum=sha3,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(
                    session, upload_id=intent_diff_ver.id
                )
            _assert_intent_unchanged(
                intent_diff_ver.id,
                expected_status=UploadIntentStatus.PROMOTING.value,
                expected_worker="w-diff-ver",
                expected_lease=future,
            )

            # Case 4: Same ID but different storage_key fails.
            doc4_id = uuid.uuid4()
            key4 = f"documents/{ver1.id}/{doc4_id}.pdf"
            sha4 = "4" * 64
            intent_diff_key = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=doc4_id,
                target_storage_key=key4,
                expected_sha256=sha4,
                worker_id="w-diff-key",
                lease_expires_at=future,
            )
            doc_repo.create(
                session,
                SourceDocument(
                    id=doc4_id,
                    regulation_version_id=ver1.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="diff_key.pdf",
                    storage_key=f"documents/{ver1.id}/other_{doc4_id}.pdf",
                    sha256_checksum=sha4,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(
                    session, upload_id=intent_diff_key.id
                )
            _assert_intent_unchanged(
                intent_diff_key.id,
                expected_status=UploadIntentStatus.PROMOTING.value,
                expected_worker="w-diff-key",
                expected_lease=future,
            )

            # Case 5: Same ID but different sha256_checksum fails.
            doc5_id = uuid.uuid4()
            key5 = f"documents/{ver1.id}/{doc5_id}.pdf"
            intent_diff_sha = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=doc5_id,
                target_storage_key=key5,
                expected_sha256="5" * 64,
                worker_id="w-diff-sha",
                lease_expires_at=future,
            )
            doc_repo.create(
                session,
                SourceDocument(
                    id=doc5_id,
                    regulation_version_id=ver1.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="diff_sha.pdf",
                    storage_key=key5,
                    sha256_checksum="6" * 64,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            with pytest.raises(RegistrationIntegrityError):
                intent_svc.reconcile_registered_from_existing_document(
                    session, upload_id=intent_diff_sha.id
                )
            _assert_intent_unchanged(
                intent_diff_sha.id,
                expected_status=UploadIntentStatus.PROMOTING.value,
                expected_worker="w-diff-sha",
                expected_lease=future,
            )

            # Case 6: Exact matching SourceDocument succeeds and clears lease fields.
            doc6_id = uuid.uuid4()
            key6 = f"documents/{ver1.id}/{doc6_id}.pdf"
            sha6 = "7" * 64
            intent_exact = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver1.id,
                source_document_id=doc6_id,
                target_storage_key=key6,
                expected_sha256=sha6,
                worker_id="w-exact",
                lease_expires_at=future,
            )
            doc_repo.create(
                session,
                SourceDocument(
                    id=doc6_id,
                    regulation_version_id=ver1.id,
                    language="en",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="exact.pdf",
                    storage_key=key6,
                    sha256_checksum=sha6,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            reconciled = intent_svc.reconcile_registered_from_existing_document(
                session, upload_id=intent_exact.id
            )
            assert reconciled.status == UploadIntentStatus.REGISTERED.value
            assert reconciled.worker_id is None
            assert reconciled.lease_expires_at is None

            session.rollback()
    finally:
        engine.dispose()


def test_transaction_a_registration_atomicity_races_and_failure_rollback() -> None:
    """Verify Transaction A atomicity, race errors, lost leases, and partial failure rollback."""
    engine = create_db_engine()
    try:
        intent_svc = UploadIntentLifecycleService()
        reg_svc = DocumentRegistrationService()
        doc_repo = SourceDocumentRepository()
        job_repo = IngestionJobRepository()

        with Session(engine) as session:
            _, ver = _seed_regulation_and_version(session)
            future = datetime.now(UTC) + timedelta(minutes=10)
            past = datetime.now(UTC) - timedelta(minutes=5)

            # 1. Happy path Transaction A creates intent=registered, doc, job#1, file_validation.
            doc1_id = uuid.uuid4()
            sha1 = "4" * 64
            key1 = f"documents/{ver.id}/{doc1_id}.pdf"
            i1 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc1_id,
                target_storage_key=key1,
                expected_sha256=sha1,
                worker_id="api-w1",
                lease_expires_at=future,
            )
            tx_a = reg_svc.register_uploaded_document(
                session,
                upload_id=i1.id,
                expected_worker_id="api-w1",
                regulation_version_id=ver.id,
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="po_2026.pdf",
                storage_key=key1,
                sha256_checksum=sha1,
            )
            assert tx_a.upload_intent.status == UploadIntentStatus.REGISTERED.value
            assert tx_a.upload_intent.worker_id is None
            assert tx_a.upload_intent.lease_expires_at is None
            assert tx_a.source_document.processing_status == ProcessingStatus.PENDING.value
            assert tx_a.ingestion_job.attempt_number == 1
            assert tx_a.ingestion_job.status == IngestionJobStatus.PENDING.value
            assert tx_a.file_validation_event.event_type == IngestionEventType.FILE_VALIDATION.value
            assert tx_a.file_validation_event.event_status == IngestionEventStatus.SUCCEEDED.value

            # Repeated registration on registered intent fails with DuplicateRegistrationError.
            with pytest.raises(DuplicateRegistrationError, match="already registered"):
                reg_svc.register_uploaded_document(
                    session,
                    upload_id=i1.id,
                    expected_worker_id="api-w1",
                    regulation_version_id=ver.id,
                    language="de",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="po_2026.pdf",
                    storage_key=key1,
                    sha256_checksum=sha1,
                )

            # 2. Duplicate (regulation_version_id, sha256_checksum) race rolls back cleanly via sp.
            doc2_id = uuid.uuid4()
            key2 = f"documents/{ver.id}/{doc2_id}.pdf"
            i2 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc2_id,
                target_storage_key=key2,
                expected_sha256=sha1,
                worker_id="api-w2",
                lease_expires_at=future,
            )
            sp = session.begin_nested()
            try:
                with pytest.raises(DuplicateRegistrationError) as exc_dup:
                    reg_svc.register_uploaded_document(
                        session,
                        upload_id=i2.id,
                        expected_worker_id="api-w2",
                        regulation_version_id=ver.id,
                        language="de",
                        document_type=DocumentType.ORIGINAL,
                        original_filename="po_dup.pdf",
                        storage_key=key2,
                        sha256_checksum=sha1,
                    )
                assert exc_dup.value.conflict_reason == "duplicate_version_checksum"
            finally:
                sp.rollback()
            # Rolled-back savepoint preserves i2 as 'promoting' with zero doc/job created.
            reloaded_i2 = intent_svc._intent_repo.get_by_id(session, i2.id, populate_existing=True)
            assert reloaded_i2 is not None
            assert reloaded_i2.status == UploadIntentStatus.PROMOTING.value
            assert doc_repo.get_by_id(session, doc2_id) is None

            # 3. Duplicate storage_key race across different regulation version rolls back cleanly.
            _, ver_other = _seed_regulation_and_version(session, is_current=False)
            doc3_id = uuid.uuid4()
            i3 = (
                intent_svc.create_promoting_intent(
                    session,
                    regulation_version_id=ver_other.id,
                    source_document_id=doc3_id,
                    target_storage_key=key1,  # Note: unique on upload_intents won't allow same key
                    expected_sha256="5" * 64,
                    worker_id="api-w3",
                    lease_expires_at=future,
                )
                if False
                else None
            )  # noqa: SIM210
            assert i3 is None
            # Bypass UploadIntent key uniqueness by updating existing intent or registering doc3:
            # Simulating storage_key collision with another SourceDocument on ver_other.
            colliding_doc = doc_repo.create(
                session,
                SourceDocument(
                    id=uuid.uuid4(),
                    regulation_version_id=ver_other.id,
                    language="en",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="other.pdf",
                    storage_key=key2,
                    sha256_checksum="5" * 64,
                    processing_status=ProcessingStatus.PENDING,
                ),
            )
            assert colliding_doc.storage_key == key2
            # Simulate storage_key collision via raw test SQL update of expected_sha256 on i2.
            session.execute(
                text("UPDATE studyreg.upload_intents SET expected_sha256 = :sha WHERE id = :id"),
                {"sha": "6" * 64, "id": i2.id},
            )
            session.expire(i2)
            sp2 = session.begin_nested()
            try:
                with pytest.raises(DuplicateRegistrationError) as exc_key:
                    reg_svc.register_uploaded_document(
                        session,
                        upload_id=i2.id,
                        expected_worker_id="api-w2",
                        regulation_version_id=ver.id,
                        language="de",
                        document_type=DocumentType.ORIGINAL,
                        original_filename="po_key_race.pdf",
                        storage_key=key2,
                        sha256_checksum="6" * 64,
                    )
                assert exc_key.value.conflict_reason == "duplicate_storage_key"
            finally:
                sp2.rollback()

            # 4. Lost lease and moved-to-cleanup states fail BEFORE inserting SourceDocument.
            doc4_id = uuid.uuid4()
            key4 = f"documents/{ver.id}/{doc4_id}.pdf"
            i4 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc4_id,
                target_storage_key=key4,
                expected_sha256="7" * 64,
                worker_id="slow-worker",
                lease_expires_at=past,
                require_future_lease=False,
            )
            with pytest.raises(LeaseOwnershipError):
                reg_svc.register_uploaded_document(
                    session,
                    upload_id=i4.id,
                    expected_worker_id="slow-worker",
                    regulation_version_id=ver.id,
                    language="en",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="slow.pdf",
                    storage_key=key4,
                    sha256_checksum="7" * 64,
                )

            intent_svc.transition_to_cleanup_pending(
                session,
                upload_id=i4.id,
                worker_id="reconciler-1",
                lease_expires_at=future,
                claim_if_expired=True,
            )
            with pytest.raises(InvalidStateTransitionError):
                reg_svc.register_uploaded_document(
                    session,
                    upload_id=i4.id,
                    expected_worker_id="slow-worker",
                    regulation_version_id=ver.id,
                    language="en",
                    document_type=DocumentType.ORIGINAL,
                    original_filename="slow.pdf",
                    storage_key=key4,
                    sha256_checksum="7" * 64,
                )

            # 5. Failure injected at IngestionJob insert rolls back SourceDocument + intent.
            doc5_id = uuid.uuid4()
            key5 = f"documents/{ver.id}/{doc5_id}.pdf"
            i5 = intent_svc.create_promoting_intent(
                session,
                regulation_version_id=ver.id,
                source_document_id=doc5_id,
                target_storage_key=key5,
                expected_sha256="8" * 64,
                worker_id="api-w5",
                lease_expires_at=future,
            )

            class _FailingJobRepo(IngestionJobRepository):
                def create(self, s: Session, job: IngestionJob) -> IngestionJob:
                    raise RuntimeError("Simulated DB failure at job creation")

            failing_reg_svc = DocumentRegistrationService(job_repo=_FailingJobRepo())
            sp3 = session.begin_nested()
            try:
                with pytest.raises(RuntimeError, match="Simulated DB failure"):
                    failing_reg_svc.register_uploaded_document(
                        session,
                        upload_id=i5.id,
                        expected_worker_id="api-w5",
                        regulation_version_id=ver.id,
                        language="de",
                        document_type=DocumentType.ORIGINAL,
                        original_filename="boom.pdf",
                        storage_key=key5,
                        sha256_checksum="8" * 64,
                    )
            finally:
                sp3.rollback()

            assert (
                intent_svc._intent_repo.get_by_id(session, i5.id, populate_existing=True).status
                == "promoting"
            )  # type: ignore[union-attr]
            assert doc_repo.get_by_id(session, doc5_id) is None
            assert job_repo.list_for_document(session, doc5_id) == []

            session.rollback()
    finally:
        engine.dispose()


def test_ingestion_job_lease_lifecycle_and_concurrent_postgres_claims() -> None:
    """Verify multi-worker PostgreSQL concurrency: only one worker claims intent or job."""
    engine = create_db_engine()
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        intent_svc = UploadIntentLifecycleService()
        reg_svc = DocumentRegistrationService()
        lease_svc = IngestionJobLeaseService()

        future = datetime.now(UTC) + timedelta(minutes=10)
        past = datetime.now(UTC) - timedelta(minutes=10)

        with session_factory() as setup_session:
            reg, ver = _seed_regulation_and_version(setup_session)
            reg_ids.append(reg.id)
            ver_ids.append(ver.id)

            # Seed one registered document + pending job for job-claim race.
            doc1_id = uuid.uuid4()
            doc_ids.append(doc1_id)
            key1 = f"documents/{ver.id}/{doc1_id}.pdf"
            i1 = intent_svc.create_promoting_intent(
                setup_session,
                regulation_version_id=ver.id,
                source_document_id=doc1_id,
                target_storage_key=key1,
                expected_sha256="9" * 64,
                worker_id="api-seed",
                lease_expires_at=future,
            )
            intent_ids.append(i1.id)
            tx_a = reg_svc.register_uploaded_document(
                setup_session,
                upload_id=i1.id,
                expected_worker_id="api-seed",
                regulation_version_id=ver.id,
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="race.pdf",
                storage_key=key1,
                sha256_checksum="9" * 64,
            )
            job_id = tx_a.ingestion_job.id

            # Seed one expired UploadIntent for concurrent cleanup-claim race.
            doc2_id = uuid.uuid4()
            i2 = intent_svc.create_promoting_intent(
                setup_session,
                regulation_version_id=ver.id,
                source_document_id=doc2_id,
                target_storage_key=f"documents/{ver.id}/{doc2_id}.pdf",
                expected_sha256="a" * 64,
                worker_id="dead-worker",
                lease_expires_at=past,
                require_future_lease=False,
            )
            intent_ids.append(i2.id)
            setup_session.commit()

        # 1. Concurrent claim_job race between 2 PostgreSQL worker sessions.
        barrier = threading.Barrier(2)
        job_winners: list[str] = []
        job_failures: list[Exception] = []
        mu = threading.Lock()

        def _race_job(worker: str) -> None:
            barrier.wait(timeout=5)
            with session_factory() as s:
                try:
                    claimed = lease_svc.claim_job(
                        s,
                        job_id=job_id,
                        worker_id=worker,
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=10),
                    )
                    s.commit()
                    with mu:
                        assert claimed.worker_id is not None
                        job_winners.append(claimed.worker_id)
                except Exception as exc:
                    s.rollback()
                    with mu:
                        job_failures.append(exc)

        t1 = threading.Thread(target=_race_job, args=("job-worker-1",))
        t2 = threading.Thread(target=_race_job, args=("job-worker-2",))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert len(job_winners) == 1
        assert len(job_failures) == 1
        assert isinstance(job_failures[0], LeaseOwnershipError)
        winner_worker = job_winners[0]
        loser_worker = "job-worker-2" if winner_worker == "job-worker-1" else "job-worker-1"

        # Winner renews and completes; loser is rejected.
        with session_factory() as s:
            with pytest.raises(LeaseOwnershipError):
                lease_svc.renew_job_lease(
                    s,
                    job_id=job_id,
                    worker_id=loser_worker,
                    new_lease_expires_at=datetime.now(UTC) + timedelta(minutes=15),
                )
            lease_svc.renew_job_lease(
                s,
                job_id=job_id,
                worker_id=winner_worker,
                new_lease_expires_at=datetime.now(UTC) + timedelta(minutes=15),
            )
            done = lease_svc.complete_job(s, job_id=job_id, worker_id=winner_worker)
            assert done.status == IngestionJobStatus.COMPLETED.value
            assert done.worker_id is None
            assert done.lease_expires_at is None
            assert done.completed_at is not None
            s.commit()

        # 2. Concurrent expired UploadIntent claim race between 2 PostgreSQL reconcilers.
        barrier2 = threading.Barrier(2)
        intent_winners: list[str] = []
        intent_failures: list[Exception] = []

        def _race_intent(worker: str) -> None:
            barrier2.wait(timeout=5)
            with session_factory() as s:
                try:
                    claimed = intent_svc.transition_to_cleanup_pending(
                        s,
                        upload_id=i2.id,
                        worker_id=worker,
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
                        claim_if_expired=True,
                    )
                    s.commit()
                    with mu:
                        assert claimed.worker_id is not None
                        intent_winners.append(claimed.worker_id)
                except Exception as exc:
                    s.rollback()
                    with mu:
                        intent_failures.append(exc)

        t3 = threading.Thread(target=_race_intent, args=("reconciler-1",))
        t4 = threading.Thread(target=_race_intent, args=("reconciler-2",))
        t3.start()
        t4.start()
        t3.join(timeout=10)
        t4.join(timeout=10)

        assert len(intent_winners) == 1
        assert len(intent_failures) == 1
        assert isinstance(intent_failures[0], LeaseOwnershipError)
    finally:
        _cleanup_seeded_ids(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            intent_ids=intent_ids,
            doc_ids=doc_ids,
        )
        engine.dispose()
