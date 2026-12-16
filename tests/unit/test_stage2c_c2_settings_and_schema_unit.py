"""Unit tests for Stage 2C-C2 settings, ORM schema invariants, offline SQL, and leases."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError

from studyreg.config import Settings
from studyreg.models import (
    DocumentType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    ProcessingStatus,
    SourceDocument,
)
from studyreg.repositories import IngestionJobRepository
from studyreg.services import IngestionJobLeaseService, LeaseOwnershipError

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI Test",
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "stage2c-c2-unit-test-secret",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "RuntimeSecretForTest#99",
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "MigrationSecretForTest#88",
    }
    data.update(overrides)
    return Settings(**data)


def test_worker_settings_defaults_and_validation() -> None:
    """Worker settings expose documented defaults and reject unsafe/invalid values."""
    cfg = _make_settings()
    assert cfg.WORKER_LEASE_SECONDS == 300
    assert cfg.WORKER_HEARTBEAT_INTERVAL_SECONDS == 60
    assert cfg.WORKER_POLL_INTERVAL_SECONDS == 2.0
    assert cfg.INGESTION_MAX_ATTEMPTS == 3
    assert cfg.WORKER_CANDIDATE_SCAN_BATCHES == 10
    assert cfg.WORKER_CANDIDATE_BATCH_SIZE == 10
    assert cfg.WORKER_CONTENTION_CACHE_SIZE == 256
    assert cfg.WORKER_MAX_CONTENTION_BACKOFF_SECONDS == 30.0

    invalid_cases: list[dict[str, object]] = [
        {"WORKER_LEASE_SECONDS": 0},
        {"WORKER_LEASE_SECONDS": -10},
        {"WORKER_LEASE_SECONDS": True},
        {"WORKER_LEASE_SECONDS": 86401},
        {"WORKER_HEARTBEAT_INTERVAL_SECONDS": 0},
        {"WORKER_HEARTBEAT_INTERVAL_SECONDS": True},
        {"WORKER_LEASE_SECONDS": 60, "WORKER_HEARTBEAT_INTERVAL_SECONDS": 60},
        {"WORKER_LEASE_SECONDS": 60, "WORKER_HEARTBEAT_INTERVAL_SECONDS": 90},
        {"WORKER_POLL_INTERVAL_SECONDS": 0.0},
        {"WORKER_POLL_INTERVAL_SECONDS": float("nan")},
        {"WORKER_POLL_INTERVAL_SECONDS": float("inf")},
        {"WORKER_POLL_INTERVAL_SECONDS": True},
        {"INGESTION_MAX_ATTEMPTS": 0},
        {"INGESTION_MAX_ATTEMPTS": True},
        {"WORKER_CANDIDATE_SCAN_BATCHES": 0},
        {"WORKER_CANDIDATE_BATCH_SIZE": 0},
        {"WORKER_CONTENTION_CACHE_SIZE": 0},
        {"WORKER_MAX_CONTENTION_BACKOFF_SECONDS": -1.0},
        {"WORKER_MAX_CONTENTION_BACKOFF_SECONDS": float("nan")},
    ]
    for bad in invalid_cases:
        with pytest.raises(ValidationError):
            _make_settings(**bad)


def test_ingestion_job_and_source_document_orm_invariants() -> None:
    """ORM enforces job_type enum, committed-pointer pairing, and schema constraint registration."""
    doc_id = uuid.uuid4()
    job_default = IngestionJob(source_document_id=doc_id)
    assert job_default.job_type == IngestionJobType.INITIAL_INGESTION.value

    for jt in IngestionJobType:
        j = IngestionJob(source_document_id=doc_id, job_type=jt)
        assert j.job_type == jt.value

    with pytest.raises(ValueError):
        IngestionJob(source_document_id=doc_id, job_type="invalid_type")

    # Nullable committed pointers default cleanly to None
    doc = SourceDocument(
        id=doc_id,
        regulation_version_id=uuid.uuid4(),
        language="de",
        document_type=DocumentType.ORIGINAL,
        original_filename="po.pdf",
        storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
        sha256_checksum="a" * 64,
    )
    assert doc.active_ingestion_job_id is None
    assert doc.last_committed_status is None
    assert doc.active_preview_generation is None

    # Partial committed pointers are rejected
    with pytest.raises(ValueError, match="all set or all None"):
        SourceDocument(
            id=doc_id,
            regulation_version_id=uuid.uuid4(),
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
            sha256_checksum="a" * 64,
            active_ingestion_job_id=uuid.uuid4(),
        )

    # Invalid last_committed_status rejected
    with pytest.raises(ValueError):
        SourceDocument(
            id=doc_id,
            regulation_version_id=uuid.uuid4(),
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="po.pdf",
            storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
            sha256_checksum="a" * 64,
            active_ingestion_job_id=uuid.uuid4(),
            last_committed_status=ProcessingStatus.FAILED.value,
            active_preview_generation=str(uuid.uuid4()),
        )

    # Unsafe active_preview_generation rejected
    for bad_gen in ("../evil", "a/b", "a\\b", "..", ".", "gen with space", ""):
        with pytest.raises(ValueError):
            SourceDocument(
                id=doc_id,
                regulation_version_id=uuid.uuid4(),
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="po.pdf",
                storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
                sha256_checksum="a" * 64,
                active_ingestion_job_id=uuid.uuid4(),
                last_committed_status=ProcessingStatus.COMPLETED.value,
                active_preview_generation=bad_gen,
            )

    # Verify table metadata contains required constraints and indexes
    jobs_table = IngestionJob.__table__
    docs_table = SourceDocument.__table__
    job_constraint_names = {c.name for c in jobs_table.constraints}
    job_index_names = {ix.name for ix in jobs_table.indexes}
    doc_constraint_names = {c.name for c in docs_table.constraints}
    doc_index_names = {ix.name for ix in docs_table.indexes}

    assert "uq_ingestion_jobs_id_source_doc" in job_constraint_names
    assert "uq_ingestion_jobs_one_active_per_doc" in job_index_names
    assert "fk_source_documents_active_job_same_doc" in doc_constraint_names
    assert "ix_source_documents_active_ingestion_job_id" in doc_index_names


def test_alembic_offline_upgrade_and_downgrade_sql_ordering() -> None:
    """Offline SQL emits valid circular FK upgrade and reverse-order downgrade DDL."""
    upgrade_buf = io.StringIO()
    cfg_up = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg_up.output_buffer = upgrade_buf
    command.upgrade(cfg_up, "864b337b90e9:f942459f5664", sql=True)
    upgrade_sql = upgrade_buf.getvalue()

    uq_pos = upgrade_sql.index("uq_ingestion_jobs_id_source_doc")
    fk_pos = upgrade_sql.index("fk_source_documents_active_job_same_doc")
    assert uq_pos < fk_pos
    assert "uq_ingestion_jobs_one_active_per_doc" in upgrade_sql
    assert "ck_ingestion_jobs_job_type_valid" in upgrade_sql
    assert "ck_source_documents_committed_pointers_all_or_none" in upgrade_sql

    downgrade_buf = io.StringIO()
    cfg_down = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg_down.output_buffer = downgrade_buf
    command.downgrade(cfg_down, "f942459f5664:864b337b90e9", sql=True)
    downgrade_sql = downgrade_buf.getvalue()

    drop_fk_pos = downgrade_sql.index("DROP CONSTRAINT fk_source_documents_active_job_same_doc")
    drop_uq_pos = downgrade_sql.index("DROP CONSTRAINT uq_ingestion_jobs_id_source_doc")
    assert drop_fk_pos < drop_uq_pos
    assert "DROP INDEX studyreg.uq_ingestion_jobs_one_active_per_doc" in downgrade_sql
    assert "DROP COLUMN job_type" in downgrade_sql


def test_candidate_query_and_lease_duration_input_validation() -> None:
    """Repository candidate query is read-only and lease service validates duration bounds."""
    mock_session = MagicMock()
    mock_session.scalars.return_value.all.return_value = []

    repo = IngestionJobRepository()
    result = repo.list_pending_candidate_batch(mock_session, None, None, 10)
    assert result == []
    mock_session.commit.assert_not_called()
    mock_session.rollback.assert_not_called()

    # Invalid cursor/limit validations
    with pytest.raises(ValueError):
        repo.list_pending_candidate_batch(mock_session, datetime.now(UTC), None, 10)
    with pytest.raises(ValueError):
        repo.list_pending_candidate_batch(mock_session, None, uuid.uuid4(), 10)
    with pytest.raises(ValueError):
        repo.list_pending_candidate_batch(mock_session, datetime.now(), uuid.uuid4(), 10)
    with pytest.raises(ValueError):
        repo.list_pending_candidate_batch(mock_session, limit=0)
    with pytest.raises(ValueError):
        repo.list_pending_candidate_batch(mock_session, limit=True)

    lease_svc = IngestionJobLeaseService(repo)
    for bad_dur in (0, -5, True, 86401):
        with pytest.raises(LeaseOwnershipError) as exc_info:
            lease_svc.claim_job(
                mock_session,
                job_id=uuid.uuid4(),
                worker_id="worker-1",
                lease_duration_seconds=bad_dur,  # type: ignore[arg-type]
            )
        assert exc_info.value.error_code == "INVALID_LEASE_DURATION"

    with pytest.raises(LeaseOwnershipError):
        lease_svc.renew_job_lease(
            mock_session,
            job_id=uuid.uuid4(),
            worker_id="worker-1",
            new_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            lease_duration_seconds=300,
        )
    with pytest.raises(LeaseOwnershipError):
        lease_svc.claim_next_pending_job(mock_session, worker_id="worker-1")
    # Sanity check unused enum import
    assert IngestionJobStatus.PENDING.value == "pending"
