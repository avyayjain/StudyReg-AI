"""Live PostgreSQL 15 integration tests for Stage 2C-C2 prerequisites, query, and leases."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from studyreg.config import Settings
from studyreg.db import create_db_engine, create_session_factory
from studyreg.models import (
    DocumentType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    Institution,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    SourceDocument,
)
from studyreg.repositories import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    IngestionJobRepository,
)
from studyreg.services import IngestionJobLeaseService, LeaseOwnershipError

pytestmark = pytest.mark.integration


def _check_postgres_reachable(settings: Settings) -> None:
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL must be reachable for integration tests: {type(exc).__name__}")
    finally:
        engine.dispose()


def _cleanup_records(
    session_factory: Any,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
) -> None:
    with session_factory() as session:
        if doc_ids:
            # Break circular active pointer before deleting jobs/documents.
            session.execute(
                text(
                    "UPDATE studyreg.source_documents "
                    "SET active_ingestion_job_id = NULL, "
                    "    last_committed_status = NULL, "
                    "    active_preview_generation = NULL "
                    "WHERE id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.ingestion_jobs WHERE source_document_id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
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


def _seed_doc(
    session_factory: Any,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
) -> SourceDocument:
    with session_factory() as session:
        inst = Institution(
            id=uuid.uuid4(),
            name=f"TU Example {uuid.uuid4().hex[:8]}",
        )
        reg = Regulation(
            id=uuid.uuid4(),
            institution_id=inst.id,
            title=f"Stage2C-C2 {uuid.uuid4().hex[:8]}",
        )
        ver = RegulationVersion(
            id=uuid.uuid4(),
            regulation_id=reg.id,
            version_label=f"v-{uuid.uuid4().hex[:8]}",
            valid_from=date(2026, 4, 1),
            is_current=True,
        )
        doc_id = uuid.uuid4()
        doc = SourceDocument(
            id=doc_id,
            regulation_version_id=ver.id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=f"documents/{ver.id}/{doc_id}.pdf",
            sha256_checksum=uuid.uuid4().hex + uuid.uuid4().hex,
            processing_status=ProcessingStatus.PENDING,
        )
        session.add_all([inst, reg, ver, doc])
        session.commit()
        reg_ids.append(reg.id)
        ver_ids.append(ver.id)
        doc_ids.append(doc.id)
        return doc


def test_schema_same_doc_composite_fk_job_type_and_single_active_index() -> None:
    """Verify PostgreSQL constraints for job_type, partial unique active job, and same-doc FK."""
    settings = Settings()
    assert settings.DATABASE_USER == "studyreg_app"
    _check_postgres_reachable(settings)

    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        doc1 = _seed_doc(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        doc2 = _seed_doc(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        job_repo = IngestionJobRepository()

        with session_factory() as session:
            # Verify initial_ingestion job persists and second active job triggers unique index
            job1 = job_repo.create(
                session,
                IngestionJob(
                    source_document_id=doc1.id,
                    job_type=IngestionJobType.INITIAL_INGESTION,
                    attempt_number=1,
                    status=IngestionJobStatus.PENDING,
                ),
            )
            job2 = job_repo.create(
                session,
                IngestionJob(
                    source_document_id=doc2.id,
                    job_type=IngestionJobType.REINGESTION,
                    attempt_number=1,
                    status=IngestionJobStatus.PENDING,
                ),
            )
            session.commit()

        # Partial unique index forbids two active ('pending'/'processing') jobs for same doc
        with session_factory() as session:
            with pytest.raises(DuplicateRecordError) as dup_exc:
                job_repo.create(
                    session,
                    IngestionJob(
                        source_document_id=doc1.id,
                        job_type=IngestionJobType.REINGESTION,
                        attempt_number=2,
                        status=IngestionJobStatus.PENDING,
                    ),
                )
            assert dup_exc.value.constraint_name == "uq_ingestion_jobs_one_active_per_doc"
            session.rollback()

        # DB CHECK rejects invalid job_type
        with session_factory() as session:
            with pytest.raises(ConstraintViolationError):
                try:
                    session.execute(
                        text(
                            "INSERT INTO studyreg.ingestion_jobs "
                            "(id, source_document_id, job_type, status, attempt_number) "
                            "VALUES (:id, :doc_id, 'bogus', 'pending', 99)"
                        ),
                        {"id": uuid.uuid4(), "doc_id": doc1.id},
                    )
                    session.flush()
                except Exception as exc:
                    from studyreg.repositories.exceptions import raise_translated_integrity_error

                    if hasattr(exc, "orig"):
                        raise_translated_integrity_error(exc, context="test")
                    raise
            session.rollback()

        # Same-document composite FK accepts own job & rejects cross-document job
        with session_factory() as session:
            session.execute(
                text(
                    "UPDATE studyreg.source_documents "
                    "SET active_ingestion_job_id = :job_id, "
                    "    last_committed_status = 'completed', "
                    "    active_preview_generation = :gen "
                    "WHERE id = :doc_id"
                ),
                {"job_id": job1.id, "gen": str(job1.id), "doc_id": doc1.id},
            )
            session.commit()

        with session_factory() as session:
            with pytest.raises(ForeignKeyViolationError):
                try:
                    session.execute(
                        text(
                            "UPDATE studyreg.source_documents "
                            "SET active_ingestion_job_id = :other_job_id, "
                            "    last_committed_status = 'completed', "
                            "    active_preview_generation = :gen "
                            "WHERE id = :doc_id"
                        ),
                        {"other_job_id": job2.id, "gen": str(job2.id), "doc_id": doc1.id},
                    )
                    session.flush()
                except Exception as exc:
                    from studyreg.repositories.exceptions import raise_translated_integrity_error

                    if hasattr(exc, "orig"):
                        raise_translated_integrity_error(exc, context="test")
                    raise
            session.rollback()

        # Nullable pointers with partial values rejected by CHECK
        with session_factory() as session:
            with pytest.raises(ConstraintViolationError):
                try:
                    session.execute(
                        text(
                            "UPDATE studyreg.source_documents "
                            "SET active_ingestion_job_id = :job_id, "
                            "    last_committed_status = NULL, "
                            "    active_preview_generation = NULL "
                            "WHERE id = :doc_id"
                        ),
                        {"job_id": job2.id, "doc_id": doc2.id},
                    )
                    session.flush()
                except Exception as exc:
                    from studyreg.repositories.exceptions import raise_translated_integrity_error

                    if hasattr(exc, "orig"):
                        raise_translated_integrity_error(exc, context="test")
                    raise
            session.rollback()
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_keyset_candidate_query_pagination_and_no_reservation() -> None:
    """Verify deterministic (created_at, id) keyset pagination without locks or starvation."""
    settings = Settings()
    _check_postgres_reachable(settings)

    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # Create 6 separate documents so each has one eligible pending job + 1 leased processing job
        base_ts = datetime(2020, 1, 1, 12, 0, 0, tzinfo=UTC)
        pending_ids: list[uuid.UUID] = []
        tie_ids = sorted([uuid.uuid4(), uuid.uuid4()])

        with session_factory() as session:
            docs = [
                _seed_doc(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
                for _ in range(7)
            ]
            for idx, doc in enumerate(docs[:6]):
                if idx in (2, 3):
                    jid = tie_ids[idx - 2]
                    ts = base_ts + timedelta(seconds=20)
                else:
                    jid = uuid.uuid4()
                    ts = base_ts + timedelta(seconds=idx * 10)
                session.execute(
                    text(
                        "INSERT INTO studyreg.ingestion_jobs "
                        "(id, source_document_id, job_type, status, attempt_number, "
                        " created_at, updated_at) "
                        "VALUES (:id, :doc_id, 'initial_ingestion', 'pending', 1, :ts, :ts)"
                    ),
                    {"id": jid, "doc_id": doc.id, "ts": ts},
                )
                pending_ids.append(jid)

            # Leased processing job on 7th doc must be excluded
            session.execute(
                text(
                    "INSERT INTO studyreg.ingestion_jobs "
                    "(id, source_document_id, job_type, status, attempt_number, "
                    " worker_id, lease_expires_at, created_at, updated_at) "
                    "VALUES (:id, :doc_id, 'initial_ingestion', 'processing', 1, "
                    " 'other-w', now() + interval '5 minutes', :ts, :ts)"
                ),
                {"id": uuid.uuid4(), "doc_id": docs[6].id, "ts": base_ts},
            )
            session.commit()

        repo = IngestionJobRepository()
        discovered: list[uuid.UUID] = []
        cursor_ts: datetime | None = None
        cursor_id: uuid.UUID | None = None

        with session_factory() as session:
            while True:
                batch = repo.list_pending_candidate_batch(
                    session,
                    after_created_at=cursor_ts,
                    after_id=cursor_id,
                    limit=2,
                )
                if not batch:
                    break
                for item in batch:
                    # Strictly read-only: no worker_id / lease assigned
                    assert item.status == IngestionJobStatus.PENDING.value
                    assert item.worker_id is None
                    assert item.lease_expires_at is None
                    if item.id in pending_ids:
                        discovered.append(item.id)
                cursor_ts = batch[-1].created_at
                cursor_id = batch[-1].id

        expected_order = [
            pending_ids[0],
            pending_ids[1],
            tie_ids[0],
            tie_ids[1],
            pending_ids[4],
            pending_ids[5],
        ]
        assert discovered == expected_order
        assert len(discovered) == len(set(discovered))
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_db_clock_lease_claim_renewal_and_expiry_fencing() -> None:
    """Verify PostgreSQL-time duration claim, renewal, wrong-owner, and expiry rejection."""
    settings = Settings()
    _check_postgres_reachable(settings)

    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        doc = _seed_doc(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        job_repo = IngestionJobRepository()
        lease_svc = IngestionJobLeaseService(job_repo)

        with session_factory() as session:
            job = job_repo.create(
                session,
                IngestionJob(
                    source_document_id=doc.id,
                    job_type=IngestionJobType.INITIAL_INGESTION,
                    attempt_number=1,
                    status=IngestionJobStatus.PENDING,
                ),
            )
            db_expiry = lease_svc.calculate_lease_expiry(session, lease_duration_seconds=300)
            db_now = session.scalar(text("SELECT now()"))
            assert db_now is not None
            assert timedelta(seconds=290) <= (db_expiry - db_now) <= timedelta(seconds=310)

            claimed = lease_svc.claim_job(
                session,
                job_id=job.id,
                worker_id="worker-host-1",
                lease_duration_seconds=300,
            )
            assert claimed.status == IngestionJobStatus.PROCESSING.value
            assert claimed.worker_id == "worker-host-1"
            assert claimed.lease_expires_at is not None
            session.commit()

        # Valid owner renews cleanly
        with session_factory() as session:
            renewed = lease_svc.renew_job_lease(
                session,
                job_id=job.id,
                worker_id="worker-host-1",
                lease_duration_seconds=600,
            )
            assert renewed.lease_expires_at is not None
            assert renewed.lease_expires_at > claimed.lease_expires_at  # type: ignore[operator]

            # Different worker cannot renew
            with pytest.raises(LeaseOwnershipError) as wrong_owner:
                lease_svc.renew_job_lease(
                    session,
                    job_id=job.id,
                    worker_id="worker-other",
                    lease_duration_seconds=300,
                )
            assert wrong_owner.value.error_code == "LOST_LEASE_OWNERSHIP"
            session.commit()

        # Force expiry in PostgreSQL time and verify renewal fails cleanly
        with session_factory() as session:
            session.execute(
                text(
                    "UPDATE studyreg.ingestion_jobs "
                    "SET lease_expires_at = now() - interval '10 seconds' "
                    "WHERE id = :id"
                ),
                {"id": job.id},
            )
            with pytest.raises(LeaseOwnershipError) as expired_exc:
                lease_svc.renew_job_lease(
                    session,
                    job_id=job.id,
                    worker_id="worker-host-1",
                    lease_duration_seconds=300,
                )
            assert expired_exc.value.error_code == "LEASE_EXPIRED"
            session.commit()
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()
