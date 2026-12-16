"""Live PostgreSQL integration tests for Stage 2C-A UploadOrchestrationService.

Runs with least-privilege runtime `studyreg_app` credentials and isolated temporary
storage directories (`tmp_path`). Never mutates project `data/` or resets `studyreg_ai`.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from studyreg.db.session import create_db_engine, create_session_factory
from studyreg.models import (
    DocumentType,
    IngestionEventType,
    IngestionJobStatus,
    Institution,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    UploadIntentStatus,
)
from studyreg.repositories import (
    IngestionEventRepository,
    IngestionJobRepository,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.services import (
    DocumentRegistrationService,
    DuplicateRegistrationError,
    RegistrationIntegrityError,
    UploadOrchestrationService,
)
from studyreg.storage import LocalDocumentStorage, PromotionStatus

pytestmark = pytest.mark.integration


def _make_local_storage(tmp_path: Path) -> LocalDocumentStorage:
    data_dir = tmp_path / "data"
    return LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=data_dir / "documents",
        temp_storage_dir=data_dir / "temp",
    )


def _cleanup_created_records(
    session_factory: Any,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
    intent_ids: list[uuid.UUID],
) -> None:
    with session_factory() as session:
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


def _seed_version(
    session_factory: Any,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
) -> tuple[Regulation, RegulationVersion]:
    with session_factory() as session:
        inst = Institution(
            id=uuid.uuid4(),
            name=f"TU Example {uuid.uuid4().hex[:8]}",
        )
        reg = Regulation(
            id=uuid.uuid4(),
            institution_id=inst.id,
            title=f"Stage2CA Test {uuid.uuid4().hex[:8]}",
        )
        ver = RegulationVersion(
            id=uuid.uuid4(),
            regulation_id=reg.id,
            version_label=f"v-{uuid.uuid4().hex[:8]}",
            valid_from=date(2026, 4, 1),
            is_current=True,
        )
        session.add_all([inst, reg, ver])
        session.commit()
        reg_ids.append(reg.id)
        ver_ids.append(ver.id)
        return reg, ver


def test_upload_orchestration_happy_path_and_duplicate_conflict(tmp_path: Path) -> None:
    """Happy path commits all records & promotes PDF; duplicate blocks second upload cleanly."""
    engine = create_db_engine()
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []

    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_user")).scalar() == "studyreg_app"

        _, ver = _seed_version(session_factory, reg_ids=reg_ids, ver_ids=ver_ids)
        storage = _make_local_storage(tmp_path)
        svc = UploadOrchestrationService(storage=storage, session_factory=session_factory)

        pdf_bytes = b"%PDF-1.7\nPr\xc3\xbcfungsordnung \xc2\xa7 15 Abs. 2\n%%EOF"
        expected_sha = hashlib.sha256(pdf_bytes).hexdigest()

        res = svc.upload_and_register(
            regulation_version_id=ver.id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename=r"C:\fake\PO_Informatik.pdf",
            chunks=[pdf_bytes[:10], pdf_bytes[10:25], pdf_bytes[25:]],
        )
        doc_ids.append(res.source_document_id)
        intent_ids.append(res.upload_id)

        assert res.promotion_status == PromotionStatus.PROMOTED
        assert res.sha256_checksum == expected_sha
        assert res.reconciled is False
        assert storage.permanent_file_exists(res.storage_key) is True
        assert not (tmp_path / "data" / "temp" / "uploads" / f"{res.upload_id}.tmp").exists()
        assert (tmp_path / "data" / "temp" / "uploads" / f"{res.upload_id}.lock").exists()

        with session_factory() as check_session:
            intent = UploadIntentRepository().get_by_id(check_session, res.upload_id)
            doc = SourceDocumentRepository().get_by_id(check_session, res.source_document_id)
            jobs = IngestionJobRepository().list_for_document(check_session, res.source_document_id)
            assert intent is not None
            assert intent.status == UploadIntentStatus.REGISTERED.value
            assert intent.worker_id is None and intent.lease_expires_at is None
            assert doc is not None
            assert doc.original_filename == "PO_Informatik.pdf"
            assert doc.processing_status == ProcessingStatus.PENDING.value
            assert len(jobs) == 1 and jobs[0].id == res.ingestion_job_id
            assert jobs[0].status == IngestionJobStatus.PENDING.value
            events = IngestionEventRepository().list_for_job(check_session, jobs[0].id)
            assert len(events) == 1
            assert events[0].event_type == IngestionEventType.FILE_VALIDATION.value

        # Second identical upload is rejected before creating a new UploadIntent or permanent PDF.
        with pytest.raises(DuplicateRegistrationError):
            svc.upload_and_register(
                regulation_version_id=ver.id,
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="dup.pdf",
                chunks=[pdf_bytes],
            )
        assert len(list((tmp_path / "data" / "documents").rglob("*.pdf"))) == 1
        with session_factory() as check_session:
            existing = SourceDocumentRepository().get_by_id(check_session, res.source_document_id)
            assert existing is not None
            assert existing.original_filename == "PO_Informatik.pdf"
    finally:
        _cleanup_created_records(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            intent_ids=intent_ids,
        )
        engine.dispose()


def test_transaction_a_failure_keeps_durable_intent_and_permanent_pdf(tmp_path: Path) -> None:
    """If promotion succeeds and Tx A fails, intent moves to cleanup_pending & PDF stays."""
    engine = create_db_engine()
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []

    try:
        _, ver = _seed_version(session_factory, reg_ids=reg_ids, ver_ids=ver_ids)
        storage = _make_local_storage(tmp_path)

        class _FailingTxAService(DocumentRegistrationService):
            def register_uploaded_document(self, session: Session, **kw: Any) -> Any:
                # Call real intent mark_registered in Tx A before failing to prove rollback.
                super().register_uploaded_document(session, **kw)
                raise RegistrationIntegrityError("Simulated Tx A failure after flush")

        svc = UploadOrchestrationService(
            storage=storage,
            session_factory=session_factory,
            registration_service=_FailingTxAService(),
        )
        payload = b"%PDF-1.7\ntransaction a rollback test\n%%EOF"
        with pytest.raises(RegistrationIntegrityError, match="Simulated Tx A failure"):
            svc.upload_and_register(
                regulation_version_id=ver.id,
                language="en",
                document_type=DocumentType.ORIGINAL,
                original_filename="rollback.pdf",
                chunks=[payload],
            )

        # Permanent PDF was NOT deleted; zero SourceDocument/Job rows were committed;
        # durable UploadIntent remains persisted in cleanup_pending.
        perm_pdfs = list((tmp_path / "data" / "documents").rglob("*.pdf"))
        assert len(perm_pdfs) == 1
        with session_factory() as check_session:
            row = check_session.execute(
                text(
                    "SELECT id, source_document_id, status, worker_id, lease_expires_at "
                    "FROM studyreg.upload_intents WHERE regulation_version_id = :vid"
                ),
                {"vid": ver.id},
            ).fetchone()
            assert row is not None
            intent_ids.append(row[0])
            assert row[2] == UploadIntentStatus.CLEANUP_PENDING.value
            assert row[3] == f"upload-{row[0]}"
            assert row[4] is not None
            assert SourceDocumentRepository().get_by_id(check_session, row[1]) is None
    finally:
        _cleanup_created_records(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            intent_ids=intent_ids,
        )
        engine.dispose()


def test_ambiguous_commit_reconciles_existing_registered_document_on_postgres(
    tmp_path: Path,
) -> None:
    """When Tx A commit succeeded on DB before client error, reconciliation returns success."""
    engine = create_db_engine()
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []

    try:
        _, ver = _seed_version(session_factory, reg_ids=reg_ids, ver_ids=ver_ids)
        storage = _make_local_storage(tmp_path)

        # Wrap session_factory so Transaction A's commit ACTUALLY commits to PostgreSQL
        # and then raises OperationalError pretending the acknowledgment packet was lost.
        call_count = 0

        def _ambiguous_session_factory() -> Session:
            nonlocal call_count
            call_count += 1
            real_session = session_factory()
            if call_count == 2:
                real_commit = real_session.commit

                def _drop_after_commit() -> None:
                    real_commit()
                    raise OperationalError("COMMIT", {}, Exception("ACK lost after commit"))

                real_session.commit = _drop_after_commit  # type: ignore[method-assign]
            return real_session

        svc = UploadOrchestrationService(
            storage=storage,
            session_factory=_ambiguous_session_factory,
        )
        payload = b"%PDF-1.7\nambiguous commit test\n%%EOF"
        res = svc.upload_and_register(
            regulation_version_id=ver.id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="ambig.pdf",
            chunks=[payload],
        )
        doc_ids.append(res.source_document_id)
        intent_ids.append(res.upload_id)

        assert res.reconciled is True
        assert res.ingestion_job_id is not None
        assert res.sha256_checksum == hashlib.sha256(payload).hexdigest()
        assert storage.permanent_file_exists(res.storage_key) is True
    finally:
        _cleanup_created_records(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            intent_ids=intent_ids,
        )
        engine.dispose()
