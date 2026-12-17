"""Live PostgreSQL 15 integration tests for Stage 2C-C3 worker, retry, and reconciliation."""

from __future__ import annotations

import hashlib
import os
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from studyreg.config import Settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.ingestion.chunking import chunk_reconstructed_document
from studyreg.ingestion.reconstruction import reconstruct_document
from studyreg.models import (
    Chunk,
    ChunkElement,
    ChunkElementType,
    ChunkEmbedding,
    DocumentPage,
    DocumentType,
    ExtractionMethod,
    IngestionEvent,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    Institution,
    Paragraph,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    Section,
    SourceDocument,
    Table,
    UploadIntent,
    UploadIntentStatus,
)
from studyreg.providers.document_parser import (
    ExtractionConfiguration,
    MockDocumentParserProvider,
)
from studyreg.repositories.derived_content import DerivedContentRepository
from studyreg.storage import LocalDocumentStorage, build_minimal_valid_png_bytes
from studyreg.storage.schemas import DEFAULT_MAX_UPLOAD_BYTES
from studyreg.worker import (
    AmbiguousCommitOutcomeError,
    IngestionWorker,
    JobExecutionContext,
    LeaseHeartbeatController,
    MaxRetryAttemptsReachedError,
    NoOpPlaceholderProcessor,
    ProcessorExecutionError,
    ProcessorExecutionResult,
    ReconciliationService,
    RetryAllocationService,
    RetryNotEligibleError,
    SingleJobExecutor,
    StagedPageSpec,
)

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


def _make_settings_and_storage(
    tmp_path: Path, **overrides: object
) -> tuple[Settings, LocalDocumentStorage]:
    data_dir = tmp_path / "data"
    doc_dir = data_dir / "documents"
    temp_dir = data_dir / "temp"
    cfg = Settings(
        DATA_DIR=data_dir,
        DOCUMENT_STORAGE_DIR=doc_dir,
        TEMP_STORAGE_DIR=temp_dir,
        **overrides,
    )
    storage = LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=doc_dir,
        temp_storage_dir=temp_dir,
        max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
    )
    storage.ensure_storage_roots()
    return cfg, storage


def _cleanup_records(
    session_factory: Any,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
    intent_ids: list[uuid.UUID] | None = None,
) -> None:
    with session_factory() as session:
        if intent_ids:
            session.execute(
                text("DELETE FROM studyreg.upload_intents WHERE id = ANY(:intent_ids)"),
                {"intent_ids": intent_ids},
            )
        if doc_ids:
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
                    "DELETE FROM studyreg.chunk_embeddings "
                    "WHERE chunk_id IN ("
                    "    SELECT id FROM studyreg.chunks WHERE source_document_id = ANY(:doc_ids)"
                    ")"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.chunk_elements WHERE source_document_id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.chunks WHERE source_document_id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.document_tables WHERE source_document_id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.paragraphs WHERE source_document_id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "UPDATE studyreg.sections SET parent_section_id = NULL "
                    "WHERE source_document_id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.sections WHERE source_document_id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.document_pages WHERE source_document_id = ANY(:doc_ids)"
                ),
                {"doc_ids": doc_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.ingestion_events "
                    "WHERE ingestion_job_id IN ("
                    "    SELECT id FROM studyreg.ingestion_jobs "
                    "    WHERE source_document_id = ANY(:doc_ids)"
                    ")"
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


def _create_permanent_pdf(
    storage: LocalDocumentStorage,
    *,
    version_id: uuid.UUID,
    doc_id: uuid.UUID,
    payload: bytes = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n",
) -> tuple[str, str]:
    storage_key = f"documents/{version_id}/{doc_id}.pdf"
    digest = hashlib.sha256(payload).hexdigest()
    with storage.create_staging_session() as staging:
        staging.write_chunk(payload)
        staging.finalize(require_pdf_header=True)
        storage.promote_staged_upload(
            staging,
            storage_key=storage_key,
            expected_sha256=digest,
        )
    return storage_key, digest


def _seed_doc_and_job(
    session_factory: Any,
    storage: LocalDocumentStorage,
    *,
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
    job_type: IngestionJobType = IngestionJobType.INITIAL_INGESTION,
    create_job: bool = True,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID | None]:
    reg_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    reg_ids.append(reg_id)
    ver_ids.append(ver_id)
    doc_ids.append(doc_id)

    storage_key, sha256 = _create_permanent_pdf(storage, version_id=ver_id, doc_id=doc_id)

    job_id: uuid.UUID | None = uuid.uuid4() if create_job else None
    with session_factory() as session:
        inst = Institution(id=uuid.uuid4(), name=f"Test Uni {reg_id.hex[:8]}")
        reg = Regulation(
            id=reg_id,
            institution_id=inst.id,
            title=f"C3 Reg {reg_id.hex[:8]}",
        )
        ver = RegulationVersion(
            id=ver_id,
            regulation_id=reg_id,
            version_label=f"v-{ver_id.hex[:6]}",
            valid_from=date(2025, 1, 1),
            is_current=True,
        )
        doc = SourceDocument(
            id=doc_id,
            regulation_version_id=ver_id,
            language="de",
            document_type=DocumentType.ORIGINAL.value,
            original_filename="spo.pdf",
            storage_key=storage_key,
            sha256_checksum=sha256,
            processing_status=ProcessingStatus.PENDING.value,
        )
        session.add_all([inst, reg, ver, doc])
        session.flush()
        if job_id is not None:
            session.add(
                IngestionJob(
                    id=job_id,
                    source_document_id=doc_id,
                    attempt_number=1,
                    job_type=job_type.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
        session.commit()
    return ver_id, doc_id, job_id


def _seed_derived_corpus(
    session_factory: Any,
    storage: LocalDocumentStorage,
    *,
    doc_id: uuid.UUID,
    job_id: uuid.UUID,
    page_count: int = 2,
    stage_valid_previews: bool = True,
    mark_status: ProcessingStatus = ProcessingStatus.COMPLETED,
) -> list[uuid.UUID]:
    """Populate realistic committed derived rows (including nested Section FK) + previews."""
    page_checksums: dict[int, str] = {}
    if stage_valid_previews:
        lock = storage.acquire_job_lock(job_id)
        try:
            storage.create_job_scratch(job_id, job_lock=lock)
            for p in range(1, page_count + 1):
                staged = storage.stage_page_preview(
                    job_id,
                    p,
                    build_minimal_valid_png_bytes(),
                    job_lock=lock,
                    require_png_header=True,
                )
                gen = storage.promote_staged_page_preview(
                    source_document_id=doc_id,
                    job_id=job_id,
                    page_number=p,
                    expected_sha256=staged.sha256,
                    job_lock=lock,
                )
                page_checksums[p] = gen.sha256
            storage.cleanup_job_scratch(job_id, job_lock=lock)
        finally:
            lock.release()

    page_ids: list[uuid.UUID] = []
    with session_factory() as session:
        parent_sec_id = uuid.uuid4()
        child_sec_id = uuid.uuid4()
        session.add(
            Section(
                id=parent_sec_id,
                source_document_id=doc_id,
                parent_section_id=None,
                section_number="§ 1",
                heading="Scope",
                section_path="§ 1",
                display_order=0,
            )
        )
        session.flush()
        session.add(
            Section(
                id=child_sec_id,
                source_document_id=doc_id,
                parent_section_id=parent_sec_id,
                section_number="Abs. 1",
                heading="Details",
                section_path="§ 1 / Abs. 1",
                display_order=1,
            )
        )
        for p in range(1, page_count + 1):
            pid = uuid.uuid4()
            page_ids.append(pid)
            meta = (
                {
                    "preview_generation": str(job_id),
                    "preview_storage_key": (
                        f"pages/{doc_id}/generations/{job_id}/page_{p:04d}.png"
                    ),
                    "preview_sha256": page_checksums[p],
                }
                if p in page_checksums
                else None
            )
            session.add(
                DocumentPage(
                    id=pid,
                    source_document_id=doc_id,
                    page_number=p,
                    extraction_method=ExtractionMethod.NATIVE_TEXT.value,
                    extracted_text=f"Original text on page {p}",
                    extraction_metadata=meta,
                )
            )
        session.flush()

        para_id = uuid.uuid4()
        table_id = uuid.uuid4()
        session.add(
            Paragraph(
                id=para_id,
                source_document_id=doc_id,
                document_page_id=page_ids[0],
                section_id=child_sec_id,
                paragraph_number="(1)",
                display_order=0,
                text="Verbindliche Prüfungsregel Absatz 1.",
            )
        )
        session.add(
            Table(
                id=table_id,
                source_document_id=doc_id,
                document_page_id=page_ids[0],
                section_id=child_sec_id,
                table_number="Table 1",
                caption="Credit Table",
                markdown_text="| Module | ECTS |\n|---|---|\n| Math | 6 |",
                structured_data={"rows": [["Math", "6"]]},
            )
        )
        chunk_id = uuid.uuid4()
        session.add(
            Chunk(
                id=chunk_id,
                source_document_id=doc_id,
                section_id=child_sec_id,
                content="§ 1 Abs. 1 Prüfungsregel und Modultabelle.",
                language="de",
                chunk_index=0,
                page_start=1,
                page_end=page_count,
                token_count=8,
            )
        )
        session.flush()
        session.add(
            ChunkElement(
                source_document_id=doc_id,
                chunk_id=chunk_id,
                element_type=ChunkElementType.PARAGRAPH.value,
                paragraph_id=para_id,
                table_id=None,
                element_order=0,
            )
        )
        session.add(
            ChunkEmbedding(
                chunk_id=chunk_id,
                embedding=[0.01] * 384,
                model_name="intfloat/multilingual-e5-small",
                dimensions=384,
            )
        )

        doc = session.get(SourceDocument, doc_id)
        assert doc is not None
        doc.processing_status = mark_status.value
        doc.page_count = page_count
        doc.active_ingestion_job_id = job_id
        doc.last_committed_status = (
            ProcessingStatus.PARTIAL.value
            if mark_status == ProcessingStatus.PARTIAL
            else ProcessingStatus.COMPLETED.value
        )
        doc.active_preview_generation = str(job_id)
        session.commit()

    return page_ids


def test_flow_a_initial_ingestion_success_and_failure(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # 1. Success path
        _, doc_ok_id, job_ok_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job_ok_id is not None

        worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=NoOpPlaceholderProcessor(placeholder_pages=2),
            settings=cfg,
            enable_heartbeat=False,
        )
        cycle = worker.run_once(max_jobs=1)
        assert len(cycle.outcomes) == 1
        assert cycle.outcomes[0].status == "completed"

        with session_factory() as session:
            doc_ok = session.get(SourceDocument, doc_ok_id)
            job_ok = session.get(IngestionJob, job_ok_id)
            assert doc_ok is not None and job_ok is not None
            assert doc_ok.processing_status == ProcessingStatus.COMPLETED.value
            assert doc_ok.last_committed_status == ProcessingStatus.COMPLETED.value
            assert doc_ok.active_ingestion_job_id == job_ok_id
            assert doc_ok.active_preview_generation == str(job_ok_id)
            assert doc_ok.page_count == 2
            assert job_ok.status == IngestionJobStatus.COMPLETED.value
            assert not storage.job_scratch_exists(job_ok_id)
            assert storage.preview_generation_exists(doc_ok_id, job_ok_id)
            assert storage.permanent_file_exists(doc_ok.storage_key)
            pages = session.scalars(
                select(DocumentPage).where(DocumentPage.source_document_id == doc_ok_id)
            ).all()
            assert len(pages) == 2
            for page in sorted(pages, key=lambda r: r.page_number):
                assert page.extraction_metadata is not None
                assert page.extraction_metadata["preview_generation"] == str(job_ok_id)
                assert page.extraction_metadata["preview_storage_key"] == (
                    f"pages/{doc_ok_id}/generations/{job_ok_id}/page_{page.page_number:04d}.png"
                )
                assert isinstance(page.extraction_metadata["preview_sha256"], str)

        # 2. Failure path (never-completed doc transitions to 'failed', PDF preserved)
        _, doc_fail_id, job_fail_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job_fail_id is not None

        class _FailingProc:
            def process(
                self, context: JobExecutionContext, *, storage: LocalDocumentStorage
            ) -> ProcessorExecutionResult:
                raise ProcessorExecutionError(
                    "Simulated failure with secret=do_not_leak",
                    error_code="PROCESSOR_EXECUTION_ERROR",
                    retryable=True,
                )

        fail_worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=_FailingProc(),
            settings=cfg,
            enable_heartbeat=False,
        )
        fail_cycle = fail_worker.run_once(max_jobs=1)
        assert len(fail_cycle.outcomes) == 1
        assert fail_cycle.outcomes[0].status == "failed"

        with session_factory() as session:
            doc_fail = session.get(SourceDocument, doc_fail_id)
            job_fail = session.get(IngestionJob, job_fail_id)
            assert doc_fail is not None and job_fail is not None
            assert doc_fail.processing_status == ProcessingStatus.FAILED.value
            assert doc_fail.active_ingestion_job_id is None
            assert doc_fail.active_preview_generation is None
            assert job_fail.status == IngestionJobStatus.FAILED.value
            assert job_fail.error_code == "PROCESSOR_EXECUTION_ERROR"
            assert not storage.job_scratch_exists(job_fail_id)
            assert storage.permanent_file_exists(doc_fail.storage_key)
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_phase1e_c_mock_derived_content_persists_with_provenance(tmp_path: Path) -> None:
    """Mock extraction/chunking/embedding persists atomic same-document derived records."""
    cfg, _storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    source_bytes = b"%PDF-1.7\nphase1e-c integration"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    try:
        with session_factory() as session:
            institution = Institution(name=f"Phase1E-C-{uuid.uuid4().hex[:8]}")
            session.add(institution)
            session.flush()
            regulation = Regulation(
                institution_id=institution.id,
                title="Phase 1E-C Mock Regulation",
                applicability_scope="institution_wide",
                visibility="public",
            )
            session.add(regulation)
            session.flush()
            reg_ids.append(regulation.id)
            version = RegulationVersion(
                regulation_id=regulation.id,
                version_label="2026",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            session.add(version)
            session.flush()
            ver_ids.append(version.id)
            document = SourceDocument(
                regulation_version_id=version.id,
                language="de",
                document_type="original",
                original_filename="phase1e-c.pdf",
                storage_key=f"phase1e-c/{uuid.uuid4().hex}.pdf",
                sha256_checksum=source_sha,
                page_count=3,
                processing_status="completed",
            )
            session.add(document)
            session.flush()
            doc_ids.append(document.id)
            for page_number in range(1, 4):
                session.add(
                    DocumentPage(
                        source_document_id=document.id,
                        page_number=page_number,
                        extraction_method="native_text",
                        extracted_text=f"Seite {page_number}",
                    )
                )
            session.commit()

        mock_pdf = tmp_path / "phase1e-c.pdf"
        mock_pdf.write_bytes(source_bytes)
        parser = MockDocumentParserProvider(page_count=3)
        extraction = parser.extract(
            mock_pdf,
            ExtractionConfiguration(
                source_document_id=str(document.id),
                source_document_version_id=str(version.id),
                source_page_count_hint=3,
            ),
        )
        reconstructed = reconstruct_document(extraction)
        chunking = chunk_reconstructed_document(
            reconstructed,
            source_document_id=str(document.id),
            target_words=650,
            overlap_words=80,
        )
        vectors = [[1.0 / 384.0 for _ in range(384)] for _ in chunking.chunks]

        with db_session(session_factory) as session:
            repo = DerivedContentRepository()
            repo.insert(
                session,
                source_document_id=document.id,
                reconstructed=reconstructed,
                chunks=chunking,
                embedding_vectors=vectors,
                embedding_model_name="intfloat/multilingual-e5-small",
            )
            session.flush()

            sections = session.scalars(
                select(Section).where(Section.source_document_id == document.id)
            ).all()
            paragraphs = session.scalars(
                select(Paragraph).where(Paragraph.source_document_id == document.id)
            ).all()
            tables = session.scalars(
                select(Table).where(Table.source_document_id == document.id)
            ).all()
            chunks = session.scalars(
                select(Chunk).where(Chunk.source_document_id == document.id)
            ).all()
            elements = session.scalars(
                select(ChunkElement).where(ChunkElement.source_document_id == document.id)
            ).all()
            embeddings = session.scalars(
                select(ChunkEmbedding).where(
                    ChunkEmbedding.chunk_id.in_([chunk.id for chunk in chunks])
                )
            ).all()
            session.commit()

        assert sections
        assert paragraphs
        assert tables
        assert chunks
        assert elements
        assert len(embeddings) == len(chunks)
        assert all(len(item.embedding) == 384 for item in embeddings)
    finally:
        _cleanup_records(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
        )
        engine.dispose()


def test_worker_keyset_fairness_and_lock_contention_prevent_starvation(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        _, _, job1_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        _, _, job2_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job1_id is not None and job2_id is not None

        # Hold job1's OS sentinel lock in another thread/handle so try_acquire_job_lock skips it.
        contended_lock = storage.acquire_job_lock(job1_id)
        try:
            worker = IngestionWorker(
                session_factory=session_factory,
                storage=storage,
                processor=NoOpPlaceholderProcessor(),
                settings=cfg,
                enable_heartbeat=False,
            )
            cycle = worker.run_once(max_jobs=1)
            assert cycle.lock_contentions >= 1
            assert len(cycle.outcomes) == 1
            assert cycle.outcomes[0].job_id == job2_id
            assert cycle.outcomes[0].status == "completed"
            assert worker.backoff_tracker.is_cooling_down(job1_id) is True

            # On second cycle, job1 is skipped via local backoff cache without lock hammering.
            cycle2 = worker.run_once(max_jobs=1)
            assert cycle2.skipped_backoff >= 1
            assert cycle2.outcomes == ()
        finally:
            contended_lock.release()
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_heartbeat_renewal_and_stale_worker_lease_fencing(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(
        tmp_path, WORKER_LEASE_SECONDS=2, WORKER_HEARTBEAT_INTERVAL_SECONDS=1
    )
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        _, doc_id, job_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job_id is not None

        # 1. LeaseHeartbeatController renews lease forward against DB clock.
        entered = threading.Event()
        proceed = threading.Event()

        class _StealableProcessor:
            def process(
                self, context: JobExecutionContext, *, storage: LocalDocumentStorage
            ) -> ProcessorExecutionResult:
                # Verify heartbeat renewal works while active, then simulate lease expiry/theft.
                from studyreg.services.lease_service import IngestionJobLeaseService

                ctrl = LeaseHeartbeatController(
                    session_factory=session_factory,
                    lease_service=IngestionJobLeaseService(),
                    context=context,
                    heartbeat_interval_seconds=1.0,
                    lease_duration_seconds=120,
                )
                assert ctrl.renew_once() is True
                assert ctrl.renewal_count == 1

                # Expire and steal DB ownership behind worker A's back!
                with session_factory() as s:
                    s.execute(
                        text(
                            "UPDATE studyreg.ingestion_jobs "
                            "SET worker_id = 'worker-b-thief', "
                            "    lease_expires_at = now() + interval '5 minutes' "
                            "WHERE id = :jid"
                        ),
                        {"jid": context.job_id},
                    )
                    s.commit()

                # Next heartbeat detects ownership loss cleanly.
                assert ctrl.renew_once() is False
                assert context.is_ownership_lost is True
                entered.set()
                proceed.wait(timeout=2.0)

                # Even if processor returns results after losing lease, executor fences Tx C.
                staged = storage.stage_page_preview(
                    context.job_id,
                    1,
                    build_minimal_valid_png_bytes(),
                    job_lock=context.job_lock,
                    require_png_header=True,
                )
                gen = storage.promote_staged_page_preview(
                    source_document_id=context.source_document_id,
                    job_id=context.job_id,
                    page_number=1,
                    expected_sha256=staged.sha256,
                    job_lock=context.job_lock,
                )
                return ProcessorExecutionResult(
                    target_status=ProcessingStatus.COMPLETED,
                    page_count=1,
                    promoted_pages=(StagedPageSpec(1, gen.sha256, gen.size_bytes),),
                )

        proceed.set()
        lock = storage.acquire_job_lock(job_id)
        try:
            executor = SingleJobExecutor(
                session_factory=session_factory,
                storage=storage,
                processor=_StealableProcessor(),
                lease_duration_seconds=30,
                heartbeat_interval_seconds=10,
                enable_heartbeat=False,
            )
            outcome = executor.execute_job(job_id=job_id, worker_id="worker-a", job_lock=lock)
        finally:
            lock.release()

        assert entered.is_set()
        assert outcome.status == "ownership_lost"
        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            job = session.get(IngestionJob, job_id)
            assert doc is not None and job is not None
            assert job.worker_id == "worker-b-thief"
            assert job.status == IngestionJobStatus.PROCESSING.value
            assert doc.active_ingestion_job_id is None
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_flow_b_reingestion_replaces_corpus_on_success_and_preserves_on_failure(
    tmp_path: Path,
) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # First seed committed document from completed job1 (including nested Sections + Chunks).
        _, doc_id, job1_id = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        job1_id = uuid.uuid4()
        job_fail_id = uuid.uuid4()
        job2_id = uuid.uuid4()
        with session_factory() as session:
            now_ts = datetime.now(UTC)
            session.add(
                IngestionJob(
                    id=job1_id,
                    source_document_id=doc_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            session.commit()
        _seed_derived_corpus(session_factory, storage, doc_id=doc_id, job_id=job1_id, page_count=2)

        # 1. Failed reingestion MUST preserve committed corpus, active gen, and status.
        with session_factory() as session:
            session.add(
                IngestionJob(
                    id=job_fail_id,
                    source_document_id=doc_id,
                    attempt_number=2,
                    job_type=IngestionJobType.REINGESTION.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            session.commit()

        class _BoomProc:
            def process(
                self, context: JobExecutionContext, *, storage: LocalDocumentStorage
            ) -> ProcessorExecutionResult:
                raise ProcessorExecutionError("OCR transient error", retryable=True)

        fail_worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=_BoomProc(),
            settings=cfg,
            enable_heartbeat=False,
        )
        fail_res = fail_worker.run_once(max_jobs=1)
        assert fail_res.outcomes[0].status == "failed"

        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            assert doc is not None
            assert doc.processing_status == ProcessingStatus.COMPLETED.value
            assert doc.last_committed_status == ProcessingStatus.COMPLETED.value
            assert doc.active_ingestion_job_id == job1_id
            assert doc.active_preview_generation == str(job1_id)
            assert storage.preview_generation_exists(doc_id, job1_id) is True
            assert (
                len(session.scalars(select(Chunk).where(Chunk.source_document_id == doc_id)).all())
                == 1
            )

        # 2. Successful reingestion purges derived rows (self-FK Sections) cleanly.
        with session_factory() as session:
            session.add(
                IngestionJob(
                    id=job2_id,
                    source_document_id=doc_id,
                    attempt_number=3,
                    job_type=IngestionJobType.REINGESTION.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            session.commit()

        ok_worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=NoOpPlaceholderProcessor(placeholder_pages=3),
            settings=cfg,
            enable_heartbeat=False,
        )
        ok_res = ok_worker.run_once(max_jobs=1)
        assert ok_res.outcomes[0].status == "completed"

        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            assert doc is not None
            assert doc.active_ingestion_job_id == job2_id
            assert doc.active_preview_generation == str(job2_id)
            assert doc.page_count == 3
            assert (
                len(session.scalars(select(Chunk).where(Chunk.source_document_id == doc_id)).all())
                == 0
            )
            assert (
                len(
                    session.scalars(
                        select(Section).where(Section.source_document_id == doc_id)
                    ).all()
                )
                == 0
            )
            pages = session.scalars(
                select(DocumentPage).where(DocumentPage.source_document_id == doc_id)
            ).all()
            assert [p.page_number for p in sorted(pages, key=lambda r: r.page_number)] == [1, 2, 3]
            for page in pages:
                assert page.extraction_metadata is not None
                assert page.extraction_metadata["preview_generation"] == str(job2_id)
                assert page.extraction_metadata["preview_storage_key"] == (
                    f"pages/{doc_id}/generations/{job2_id}/page_{page.page_number:04d}.png"
                )
                assert isinstance(page.extraction_metadata["preview_sha256"], str)
            assert storage.preview_generation_exists(doc_id, job2_id) is True
            assert (
                storage.preview_generation_exists(doc_id, job1_id) is True
            )  # unreferenced until reconciliation
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_flow_c_preview_repair_preserves_corpus_on_failure_and_restores_status_on_success(
    tmp_path: Path,
) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        _, doc_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig_job_id = uuid.uuid4()
        repair_fail_id = uuid.uuid4()
        repair_ok_id = uuid.uuid4()
        with session_factory() as session:
            now_ts = datetime.now(UTC)
            session.add(
                IngestionJob(
                    id=orig_job_id,
                    source_document_id=doc_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            session.commit()

        # Seed committed PARTIAL doc with valid generation missing page 2 PNG, marked DEGRADED.
        _seed_derived_corpus(
            session_factory,
            storage,
            doc_id=doc_id,
            job_id=orig_job_id,
            page_count=2,
            stage_valid_previews=True,
            mark_status=ProcessingStatus.PARTIAL,
        )
        old_p2_path = (
            tmp_path
            / "data"
            / "pages"
            / str(doc_id)
            / "generations"
            / str(orig_job_id)
            / "page_0002.png"
        )
        old_p2_path.unlink()
        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            assert doc is not None
            doc.processing_status = ProcessingStatus.DEGRADED.value
            session.add(
                IngestionJob(
                    id=repair_fail_id,
                    source_document_id=doc_id,
                    attempt_number=2,
                    job_type=IngestionJobType.PREVIEW_REPAIR.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            session.commit()

        # 1. Failed Flow C repair NEVER downgrades degraded doc to failed & preserves derived rows!
        class _FailRepair:
            def process(
                self, context: JobExecutionContext, *, storage: LocalDocumentStorage
            ) -> ProcessorExecutionResult:
                raise ProcessorExecutionError("Temporary disk write error", retryable=True)

        fail_worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=_FailRepair(),
            settings=cfg,
            enable_heartbeat=False,
        )
        assert fail_worker.run_once(max_jobs=1).outcomes[0].status == "failed"

        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            assert doc is not None
            assert doc.processing_status == ProcessingStatus.DEGRADED.value
            assert doc.last_committed_status == ProcessingStatus.PARTIAL.value
            assert doc.active_preview_generation == str(orig_job_id)
            assert (
                len(session.scalars(select(Chunk).where(Chunk.source_document_id == doc_id)).all())
                == 1
            )

        # 2. Successful Flow C repair activates repair gen & restores status without purge.
        with session_factory() as session:
            session.add(
                IngestionJob(
                    id=repair_ok_id,
                    source_document_id=doc_id,
                    attempt_number=3,
                    job_type=IngestionJobType.PREVIEW_REPAIR.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            session.commit()

        ok_worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=NoOpPlaceholderProcessor(),
            settings=cfg,
            enable_heartbeat=False,
        )
        assert ok_worker.run_once(max_jobs=1).outcomes[0].status == "completed"

        with session_factory() as session:
            doc = session.get(SourceDocument, doc_id)
            assert doc is not None
            assert doc.processing_status == ProcessingStatus.PARTIAL.value
            # Blocker 3: active_ingestion_job_id stays orig_job_id while preview advances.
            assert doc.active_ingestion_job_id == orig_job_id
            assert doc.active_preview_generation == str(repair_ok_id)
            assert (
                len(session.scalars(select(Chunk).where(Chunk.source_document_id == doc_id)).all())
                == 1
            )
            repaired_pages = session.scalars(
                select(DocumentPage)
                .where(DocumentPage.source_document_id == doc_id)
                .order_by(DocumentPage.page_number.asc())
            ).all()
            assert [p.page_number for p in repaired_pages] == [1, 2]
            for rp in repaired_pages:
                assert rp.extraction_metadata is not None
                assert rp.extraction_metadata["preview_generation"] == str(repair_ok_id)
                assert rp.extraction_metadata["preview_storage_key"] == (
                    f"pages/{doc_id}/generations/{repair_ok_id}/page_{rp.page_number:04d}.png"
                )
                assert (
                    rp.extraction_metadata["preview_sha256"]
                    == hashlib.sha256(
                        storage.read_preview_generation_page(doc_id, repair_ok_id, rp.page_number)
                    ).hexdigest()
                )
            assert storage.preview_generation_exists(doc_id, repair_ok_id) is True

        # Old preview generation is no longer active and is cleaned cleanly by Reconciliation!
        with ReconciliationService(
            session_factory=session_factory, storage=storage, settings=cfg
        ) as reconciler:
            rec = reconciler.run_once(
                dry_run=False, grace_seconds=0, batch_size=50, now_epoch=time.time() + 100
            )
            assert (doc_id, orig_job_id) in rec.generations_cleaned
            assert (doc_id, repair_ok_id) in rec.generations_skipped_active
            assert storage.preview_generation_exists(doc_id, orig_job_id) is False
            assert storage.preview_generation_exists(doc_id, repair_ok_id) is True
            with session_factory() as session:
                doc_after = session.get(SourceDocument, doc_id)
                assert doc_after is not None
                assert doc_after.active_ingestion_job_id == orig_job_id
                assert doc_after.active_preview_generation == str(repair_ok_id)
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_retry_allocation_service_rules_and_guards(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path, INGESTION_MAX_ATTEMPTS=2)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    allocator = RetryAllocationService(max_attempts=2)

    try:
        _, doc_id, job1_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job1_id is not None

        # Mark attempt 1 failed cleanly with retryable error_code.
        with db_session(session_factory) as session:
            now_ts = datetime.now(UTC)
            job1 = session.get(IngestionJob, job1_id)
            doc = session.get(SourceDocument, doc_id)
            assert job1 is not None and doc is not None
            job1.status = IngestionJobStatus.FAILED.value
            job1.started_at = now_ts - timedelta(seconds=10)
            job1.completed_at = now_ts
            job1.error_code = "PROCESSOR_EXECUTION_ERROR"
            job1.sanitized_error_message = "Transient failure"
            doc.processing_status = ProcessingStatus.FAILED.value
            session.commit()

        with db_session(session_factory) as session:
            job2 = allocator.allocate_retry(session, failed_job_id=job1_id)
            session.commit()
            assert job2.attempt_number == 2
            assert job2.job_type == IngestionJobType.INITIAL_INGESTION.value
            assert job2.status == IngestionJobStatus.PENDING.value
            events = session.scalars(
                select(IngestionEvent).where(IngestionEvent.ingestion_job_id == job2.id)
            ).all()
            assert len(events) == 1

        # Active pending job2 blocks duplicate retry allocation!
        with pytest.raises(RetryNotEligibleError, match="active pending or processing"):
            with db_session(session_factory) as session:
                allocator.allocate_retry(session, failed_job_id=job1_id)

        # Mark attempt 2 failed too -> max_attempts=2 ceiling rejects attempt 3.
        with db_session(session_factory) as session:
            now_ts = datetime.now(UTC)
            j2 = session.get(IngestionJob, job2.id)
            assert j2 is not None
            j2.status = IngestionJobStatus.FAILED.value
            j2.started_at = now_ts - timedelta(seconds=10)
            j2.completed_at = now_ts
            j2.error_code = "PROCESSOR_EXECUTION_ERROR"
            j2.sanitized_error_message = "Transient failure 2"
            session.commit()

        with pytest.raises(MaxRetryAttemptsReachedError):
            with db_session(session_factory) as session:
                allocator.allocate_retry(session, failed_job_id=job2.id)

        # Permanent error code rejected cleanly even on attempt 1.
        _, perm_doc_id, perm_job_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert perm_job_id is not None
        with db_session(session_factory) as session:
            now_ts = datetime.now(UTC)
            pj = session.get(IngestionJob, perm_job_id)
            pd = session.get(SourceDocument, perm_doc_id)
            assert pj is not None and pd is not None
            pj.status = IngestionJobStatus.FAILED.value
            pj.started_at = now_ts - timedelta(seconds=10)
            pj.completed_at = now_ts
            pj.error_code = "CORRUPT_PDF"
            pj.sanitized_error_message = "Corrupt PDF bytes"
            pd.processing_status = ProcessingStatus.FAILED.value
            session.commit()

        with pytest.raises(RetryNotEligibleError, match="permanent/non-retryable"):
            with db_session(session_factory) as session:
                allocator.allocate_retry(session, failed_job_id=perm_job_id)
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_reconciliation_service_dry_run_expired_leases_generations_and_degraded_repair(
    tmp_path: Path,
) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []

    try:
        # 1. Expired processing job without live OS lock -> abandoned lease reclaimable.
        _, expired_doc_id, expired_job_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert expired_job_id is not None
        with session_factory() as session:
            db_now = session.scalar(select(func.now()))
            assert db_now is not None
            ej = session.get(IngestionJob, expired_job_id)
            ed = session.get(SourceDocument, expired_doc_id)
            assert ej is not None and ed is not None
            ej.status = IngestionJobStatus.PROCESSING.value
            ej.worker_id = "dead-worker"
            ej.lease_expires_at = db_now - timedelta(minutes=5)
            ed.processing_status = ProcessingStatus.PROCESSING.value
            session.commit()

        # 2. Expired processing job WITH held OS lock -> contended, must NOT be touched!
        _, contended_doc_id, contended_job_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert contended_job_id is not None
        with session_factory() as session:
            db_now = session.scalar(select(func.now()))
            assert db_now is not None
            cj = session.get(IngestionJob, contended_job_id)
            cd = session.get(SourceDocument, contended_doc_id)
            assert cj is not None and cd is not None
            cj.status = IngestionJobStatus.PROCESSING.value
            cj.worker_id = "live-worker"
            cj.lease_expires_at = db_now - timedelta(minutes=5)
            cd.processing_status = ProcessingStatus.PROCESSING.value
            session.commit()
        contended_lock = storage.acquire_job_lock(contended_job_id)

        # 3. Committed doc whose active preview generation PNG is corrupted -> degraded + repair!
        _, degraded_doc_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig_gen_id = uuid.uuid4()
        old_superseded_gen_id = uuid.uuid4()
        with session_factory() as session:
            now_ts = datetime.now(UTC)
            session.add(
                IngestionJob(
                    id=orig_gen_id,
                    source_document_id=degraded_doc_id,
                    attempt_number=2,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            session.add(
                IngestionJob(
                    id=old_superseded_gen_id,
                    source_document_id=degraded_doc_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.FAILED.value,
                    started_at=now_ts - timedelta(seconds=30),
                    completed_at=now_ts - timedelta(seconds=20),
                    error_code="PROCESSOR_EXECUTION_ERROR",
                    sanitized_error_message="Simulated prior failed generation.",
                )
            )
            session.commit()
        _seed_derived_corpus(
            session_factory, storage, doc_id=degraded_doc_id, job_id=orig_gen_id, page_count=1
        )
        # Create an old unreferenced generation (old_superseded_gen_id) & scratch dir.
        old_lock = storage.acquire_job_lock(old_superseded_gen_id)
        try:
            storage.create_job_scratch(old_superseded_gen_id, job_lock=old_lock)
            staged = storage.stage_page_preview(
                old_superseded_gen_id,
                1,
                build_minimal_valid_png_bytes(),
                job_lock=old_lock,
                require_png_header=True,
            )
            storage.promote_staged_page_preview(
                source_document_id=degraded_doc_id,
                job_id=old_superseded_gen_id,
                page_number=1,
                expected_sha256=staged.sha256,
                job_lock=old_lock,
            )
        finally:
            old_lock.release()

        # Corrupt active committed page_0001.png on disk!
        active_png = (
            tmp_path
            / "data"
            / "pages"
            / str(degraded_doc_id)
            / "generations"
            / str(orig_gen_id)
            / "page_0001.png"
        )
        active_png.write_bytes(b"corrupted-bytes")

        # 4. Expired unbacked UploadIntent + old orphan staged payload.
        expired_intent_id = uuid.uuid4()
        intent_ids.append(expired_intent_id)
        with storage.create_staging_session(expired_intent_id) as sess:
            sess.write_chunk(b"%PDF-1.7\norphan")
            sess.finalize()
        with session_factory() as session:
            db_now = session.scalar(select(func.now()))
            assert db_now is not None
            session.add(
                UploadIntent(
                    id=expired_intent_id,
                    regulation_version_id=ver_ids[0],
                    source_document_id=uuid.uuid4(),
                    target_storage_key=f"documents/{ver_ids[0]}/{uuid.uuid4()}.pdf",
                    expected_sha256="c" * 64,
                    status=UploadIntentStatus.PROMOTING.value,
                    worker_id="crashed-uploader",
                    lease_expires_at=db_now - timedelta(minutes=10),
                )
            )
            session.commit()

        # 5. Orphan staged `.tmp` upload + expired promoting UploadIntent backed by committed doc.
        orphan_upload_id = uuid.uuid4()
        with storage.create_staging_session(orphan_upload_id) as sess:
            sess.write_chunk(b"%PDF-1.7\nunbacked-orphan")
            sess.finalize()

        registered_intent_id = uuid.uuid4()
        intent_ids.append(registered_intent_id)
        with session_factory() as session:
            db_now = session.scalar(select(func.now()))
            assert db_now is not None
            committed_doc = session.get(SourceDocument, degraded_doc_id)
            assert committed_doc is not None
            session.add(
                UploadIntent(
                    id=registered_intent_id,
                    regulation_version_id=committed_doc.regulation_version_id,
                    source_document_id=committed_doc.id,
                    target_storage_key=committed_doc.storage_key,
                    expected_sha256=committed_doc.sha256_checksum,
                    status=UploadIntentStatus.PROMOTING.value,
                    worker_id="crashed-after-tx-a",
                    lease_expires_at=db_now - timedelta(minutes=10),
                )
            )
            session.commit()

        # Simulate dead worker having left its released sentinel on disk.
        dead_lock = storage.acquire_job_lock(expired_job_id)
        dead_lock.release()

        try:
            reconciler = ReconciliationService(
                session_factory=session_factory,
                storage=storage,
                settings=cfg,
            )
            future_now = time.time() + 7200

            # Pre-check: dry_run=True detects expired job & degraded repair WITHOUT mutating DB.
            pre_dry = reconciler.run_once(
                dry_run=True,
                grace_seconds=60,
                batch_size=50,
                now_epoch=future_now,
            )
            assert expired_job_id in pre_dry.expired_jobs_failed
            assert orphan_upload_id in pre_dry.staged_uploads_cleaned
            assert degraded_doc_id in pre_dry.degraded_documents_detected
            assert pre_dry.repair_jobs_scheduled == ()

            # Step A: within grace period (now_epoch=current time), aged-guarded cleanup is skipped!
            within_grace = reconciler.run_once(
                dry_run=False,
                grace_seconds=999999,
                batch_size=50,
            )
            assert old_superseded_gen_id in within_grace.scratch_skipped_grace
            assert (
                degraded_doc_id,
                old_superseded_gen_id,
            ) in within_grace.generations_skipped_grace
            assert orphan_upload_id in within_grace.staged_uploads_skipped_grace
            assert storage.job_scratch_exists(old_superseded_gen_id) is True

            assert expired_job_id in within_grace.expired_jobs_failed
            assert contended_job_id in within_grace.expired_jobs_contended
            assert degraded_doc_id in within_grace.degraded_documents_detected
            assert len(within_grace.repair_jobs_scheduled) == 1
            assert expired_intent_id in within_grace.upload_intents_cleaned
            assert registered_intent_id in within_grace.upload_intents_reconciled_registered

            # Step B: dry-run past grace reports scratch & unreferenced generation without deleting.
            dry_report = reconciler.run_once(
                dry_run=True,
                grace_seconds=60,
                batch_size=50,
                now_epoch=future_now,
            )
            assert contended_job_id in dry_report.expired_jobs_contended
            assert old_superseded_gen_id in dry_report.scratch_cleaned
            assert (degraded_doc_id, old_superseded_gen_id) in dry_report.generations_cleaned
            assert (degraded_doc_id, orig_gen_id) in dry_report.generations_skipped_active
            assert degraded_doc_id in dry_report.degraded_documents_detected
            assert dry_report.repair_jobs_scheduled == ()
            assert storage.job_scratch_exists(old_superseded_gen_id) is True
            assert storage.preview_generation_exists(degraded_doc_id, old_superseded_gen_id) is True

            # Step C: real pass past grace removes scratch & unreferenced generation safely.
            real_report = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=50,
                now_epoch=future_now,
            )
            assert contended_job_id in real_report.expired_jobs_contended
            assert old_superseded_gen_id in real_report.scratch_cleaned
            assert (degraded_doc_id, old_superseded_gen_id) in real_report.generations_cleaned
            assert storage.job_scratch_exists(old_superseded_gen_id) is False
            assert (
                storage.preview_generation_exists(degraded_doc_id, old_superseded_gen_id) is False
            )
            assert storage.preview_generation_exists(degraded_doc_id, orig_gen_id) is True
            assert degraded_doc_id in real_report.degraded_documents_detected
            assert real_report.repair_jobs_scheduled == ()
            assert orphan_upload_id in real_report.staged_uploads_cleaned
            assert storage.list_staged_upload_entries() == []

            with session_factory() as session:
                ej = session.get(IngestionJob, expired_job_id)
                cj = session.get(IngestionJob, contended_job_id)
                dd = session.get(SourceDocument, degraded_doc_id)
                repair_job = session.get(IngestionJob, within_grace.repair_jobs_scheduled[0])
                ei = session.get(UploadIntent, expired_intent_id)
                ri = session.get(UploadIntent, registered_intent_id)
                assert ri is not None and ri.status == UploadIntentStatus.REGISTERED.value
                assert ej is not None and ej.status == IngestionJobStatus.FAILED.value
                assert ej.error_code == "WORKER_LEASE_EXPIRED"
                assert cj is not None and cj.status == IngestionJobStatus.PROCESSING.value
                assert dd is not None
                assert dd.processing_status == ProcessingStatus.DEGRADED.value
                assert dd.last_committed_status == ProcessingStatus.COMPLETED.value
                assert dd.active_preview_generation == str(orig_gen_id)
                assert storage.permanent_file_exists(dd.storage_key) is True
                assert repair_job is not None
                assert repair_job.job_type == IngestionJobType.PREVIEW_REPAIR.value
                assert repair_job.status == IngestionJobStatus.PENDING.value
                assert ei is not None and ei.status == UploadIntentStatus.CLEANED.value

            # Step D: running reconciliation again is idempotent (no duplicate repair job!).
            second_report = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=50,
                now_epoch=future_now,
            )
            assert degraded_doc_id in second_report.degraded_documents_detected
            assert second_report.repair_jobs_scheduled == ()
        finally:
            contended_lock.release()
    finally:
        _cleanup_records(
            session_factory,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            intent_ids=intent_ids,
        )
        engine.dispose()
        assert os.path.exists(tmp_path)


def test_ambiguous_transaction_c_outcomes_and_preservation(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # Case 1: Commit succeeds on DB, client raises OperationalError -> fresh inspection sees
        # committed state and returns completed without Transaction F or generation removal.
        _, doc1_id, job1_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job1_id is not None

        class _SingleWrapFactory:
            def __init__(self) -> None:
                self.tx_index = 0

            def __call__(self) -> Any:
                self.tx_index += 1
                real_sess = session_factory()
                if self.tx_index == 2:
                    orig_commit = real_sess.commit

                    def _flaky_commit() -> None:
                        orig_commit()
                        raise OperationalError("COMMIT", {}, Exception("ack lost"))

                    real_sess.commit = _flaky_commit  # type: ignore[method-assign]
                return real_sess

        lock1 = storage.acquire_job_lock(job1_id)
        try:
            exec1 = SingleJobExecutor(
                session_factory=_SingleWrapFactory(),  # type: ignore[arg-type]
                storage=storage,
                processor=NoOpPlaceholderProcessor(),
                lease_duration_seconds=60,
                heartbeat_interval_seconds=20,
                enable_heartbeat=False,
            )
            outcome1 = exec1.execute_job(job_id=job1_id, worker_id="w1", job_lock=lock1)
        finally:
            lock1.release()

        assert outcome1.status == "completed"
        assert storage.preview_generation_exists(doc1_id, job1_id) is True

        # Case 2: Commit fails BEFORE committing and fresh inspection confirms uncommitted -> Tx F.
        _, doc2_id, job2_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job2_id is not None

        class _UncommittedWrapFactory:
            def __init__(self) -> None:
                self.tx_index = 0

            def __call__(self) -> Any:
                self.tx_index += 1
                real_sess = session_factory()
                if self.tx_index == 2:

                    def _fail_before_commit() -> None:
                        real_sess.rollback()
                        raise OperationalError("COMMIT", {}, Exception("connection reset"))

                    real_sess.commit = _fail_before_commit  # type: ignore[method-assign]
                return real_sess

        lock2 = storage.acquire_job_lock(job2_id)
        try:
            exec2 = SingleJobExecutor(
                session_factory=_UncommittedWrapFactory(),  # type: ignore[arg-type]
                storage=storage,
                processor=NoOpPlaceholderProcessor(),
                lease_duration_seconds=60,
                heartbeat_interval_seconds=20,
                enable_heartbeat=False,
            )
            outcome2 = exec2.execute_job(job_id=job2_id, worker_id="w2", job_lock=lock2)
        finally:
            lock2.release()

        assert outcome2.status == "failed"
        with session_factory() as s:
            j2 = s.get(IngestionJob, job2_id)
            d2 = s.get(SourceDocument, doc2_id)
            assert j2 is not None and j2.status == IngestionJobStatus.FAILED.value
            assert d2 is not None and d2.processing_status == ProcessingStatus.FAILED.value

        # Case 3: DB unavailable during BOTH Tx C commit and verification ->
        # AmbiguousCommitOutcomeError propagates, no Tx F, candidate generation stays intact.
        _, doc3_id, job3_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job3_id is not None

        class _UnavailableVerifyFactory:
            def __init__(self) -> None:
                self.tx_index = 0

            def __call__(self) -> Any:
                self.tx_index += 1
                if self.tx_index == 3:
                    raise OperationalError("SELECT", {}, Exception("db still unreachable"))
                real_sess = session_factory()
                if self.tx_index == 2:

                    def _drop_on_commit() -> None:
                        real_sess.rollback()
                        raise OperationalError("COMMIT", {}, Exception("db dropped"))

                    real_sess.commit = _drop_on_commit  # type: ignore[method-assign]
                return real_sess

        lock3 = storage.acquire_job_lock(job3_id)
        try:
            exec3 = SingleJobExecutor(
                session_factory=_UnavailableVerifyFactory(),  # type: ignore[arg-type]
                storage=storage,
                processor=NoOpPlaceholderProcessor(),
                lease_duration_seconds=60,
                heartbeat_interval_seconds=20,
                enable_heartbeat=False,
            )
            with pytest.raises(AmbiguousCommitOutcomeError):
                exec3.execute_job(job_id=job3_id, worker_id="w3", job_lock=lock3)
        finally:
            lock3.release()

        with session_factory() as s:
            j3 = s.get(IngestionJob, job3_id)
            d3 = s.get(SourceDocument, doc3_id)
            assert j3 is not None and j3.status == IngestionJobStatus.PROCESSING.value
            assert d3 is not None and d3.processing_status == ProcessingStatus.PROCESSING.value
        assert storage.preview_generation_exists(doc3_id, job3_id) is True
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_invalid_job_document_states_resolve_terminally_without_repolling(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # 1. Invalid initial_ingestion targeting an already-committed document.
        _, comm_doc_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig_job_id = uuid.uuid4()
        bad_init_job_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=orig_job_id,
                    source_document_id=comm_doc_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        _seed_derived_corpus(
            session_factory, storage, doc_id=comm_doc_id, job_id=orig_job_id, page_count=1
        )
        with session_factory() as s:
            s.add(
                IngestionJob(
                    id=bad_init_job_id,
                    source_document_id=comm_doc_id,
                    attempt_number=2,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            s.commit()

        # 2. Invalid reingestion targeting an uncommitted pending document.
        _, uncomm_doc_id, bad_reing_job_id = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            job_type=IngestionJobType.REINGESTION,
        )
        assert bad_reing_job_id is not None

        # 3. Invalid preview_repair targeting a COMPLETED (non-DEGRADED) document.
        _, comp_doc_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        comp_orig_id = uuid.uuid4()
        bad_repair_job_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=comp_orig_id,
                    source_document_id=comp_doc_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        _seed_derived_corpus(
            session_factory, storage, doc_id=comp_doc_id, job_id=comp_orig_id, page_count=1
        )
        with session_factory() as s:
            s.add(
                IngestionJob(
                    id=bad_repair_job_id,
                    source_document_id=comp_doc_id,
                    attempt_number=2,
                    job_type=IngestionJobType.PREVIEW_REPAIR.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            s.commit()

        worker = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=NoOpPlaceholderProcessor(),
            settings=cfg,
            enable_heartbeat=False,
        )
        cycle = worker.run_once(max_jobs=10)
        assert len(cycle.outcomes) == 3
        for out in cycle.outcomes:
            assert out.status == "failed"
            assert out.error_code == "INVALID_JOB_DOCUMENT_STATE"

        # Repeated worker cycle finds NO pending jobs cleanly.
        next_cycle = worker.run_once(max_jobs=10)
        assert next_cycle.candidates_seen == 0
        assert next_cycle.outcomes == ()

        allocator = RetryAllocationService(max_attempts=5)
        with session_factory() as s:
            for jid in (bad_init_job_id, bad_reing_job_id, bad_repair_job_id):
                job = s.get(IngestionJob, jid)
                assert job is not None
                assert job.status == IngestionJobStatus.FAILED.value
                assert job.error_code == "INVALID_JOB_DOCUMENT_STATE"
                with pytest.raises(RetryNotEligibleError):
                    allocator.allocate_retry(s, failed_job_id=jid)

            d_comm = s.get(SourceDocument, comm_doc_id)
            d_uncomm = s.get(SourceDocument, uncomm_doc_id)
            d_comp = s.get(SourceDocument, comp_doc_id)
            assert d_comm is not None
            assert d_comm.processing_status == ProcessingStatus.COMPLETED.value
            assert d_comm.active_ingestion_job_id == orig_job_id
            assert d_uncomm is not None
            assert d_uncomm.processing_status == ProcessingStatus.PENDING.value
            assert d_comp is not None
            assert d_comp.processing_status == ProcessingStatus.COMPLETED.value
            assert d_comp.active_ingestion_job_id == comp_orig_id
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_repair_scheduling_respects_active_reingestion_and_concurrency(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    allocator = RetryAllocationService(max_attempts=3)

    try:
        # 1. Committed COMPLETED doc with active REINGESTION and missing preview -> never degraded!
        _, doc1_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig1_id = uuid.uuid4()
        reing1_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=orig1_id,
                    source_document_id=doc1_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        _seed_derived_corpus(
            session_factory,
            storage,
            doc_id=doc1_id,
            job_id=orig1_id,
            page_count=1,
            stage_valid_previews=False,
        )
        with session_factory() as s:
            s.add(
                IngestionJob(
                    id=reing1_id,
                    source_document_id=doc1_id,
                    attempt_number=2,
                    job_type=IngestionJobType.REINGESTION.value,
                    status=IngestionJobStatus.PROCESSING.value,
                    worker_id="reing-worker",
                    started_at=datetime.now(UTC),
                    lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
                )
            )
            s.commit()

        with db_session(session_factory) as s:
            res = allocator.schedule_preview_repair_job(
                s, source_document_id=doc1_id, reason="missing", if_not_active=True
            )
            s.commit()
            assert res is None

        reconciler = ReconciliationService(
            session_factory=session_factory, storage=storage, settings=cfg
        )
        rec_report = reconciler.run_once(dry_run=False, grace_seconds=3600, batch_size=50)
        assert doc1_id not in rec_report.degraded_documents_detected
        assert rec_report.repair_jobs_scheduled == ()

        with session_factory() as s:
            d1 = s.get(SourceDocument, doc1_id)
            assert d1 is not None and d1.processing_status == ProcessingStatus.COMPLETED.value
            jobs1 = s.scalars(
                select(IngestionJob).where(IngestionJob.source_document_id == doc1_id)
            ).all()
            assert len(jobs1) == 2

        # 2. No active job -> concurrent callers schedule at most ONE repair job & mark DEGRADED.
        _, doc2_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig2_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=orig2_id,
                    source_document_id=doc2_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        _seed_derived_corpus(
            session_factory,
            storage,
            doc_id=doc2_id,
            job_id=orig2_id,
            page_count=1,
            stage_valid_previews=False,
        )

        barrier = threading.Barrier(2)
        results: list[uuid.UUID | None] = []

        def _race() -> None:
            barrier.wait(timeout=5.0)
            with db_session(session_factory) as sess:
                created = allocator.schedule_preview_repair_job(
                    sess, source_document_id=doc2_id, reason="missing", if_not_active=True
                )
                sess.commit()
                results.append(created.id if created is not None else None)

        t1 = threading.Thread(target=_race)
        t2 = threading.Thread(target=_race)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        created_ids = [r for r in results if r is not None]
        assert len(created_ids) == 1
        assert len(results) == 2

        with session_factory() as s:
            d2 = s.get(SourceDocument, doc2_id)
            assert d2 is not None and d2.processing_status == ProcessingStatus.DEGRADED.value
            jobs2 = s.scalars(
                select(IngestionJob).where(
                    IngestionJob.source_document_id == doc2_id,
                    IngestionJob.status.in_(
                        (IngestionJobStatus.PENDING.value, IngestionJobStatus.PROCESSING.value)
                    ),
                )
            ).all()
            assert len(jobs2) == 1
            assert jobs2[0].job_type == IngestionJobType.PREVIEW_REPAIR.value
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_bounded_committed_preview_reconciliation_cursor_pagination(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        for _ in range(3):
            _, d_id, _ = _seed_doc_and_job(
                session_factory,
                storage,
                reg_ids=reg_ids,
                ver_ids=ver_ids,
                doc_ids=doc_ids,
                create_job=False,
            )
            j_id = uuid.uuid4()
            with session_factory() as s:
                now_ts = datetime.now(UTC)
                s.add(
                    IngestionJob(
                        id=j_id,
                        source_document_id=d_id,
                        attempt_number=1,
                        job_type=IngestionJobType.INITIAL_INGESTION.value,
                        status=IngestionJobStatus.COMPLETED.value,
                        started_at=now_ts - timedelta(seconds=10),
                        completed_at=now_ts,
                    )
                )
                s.commit()
            _seed_derived_corpus(
                session_factory,
                storage,
                doc_id=d_id,
                job_id=j_id,
                page_count=1,
                stage_valid_previews=False,
            )

        reconciler = ReconciliationService(
            session_factory=session_factory, storage=storage, settings=cfg
        )
        seen_degraded: set[uuid.UUID] = set()
        for _ in range(4):
            rep = reconciler.run_once(dry_run=False, grace_seconds=3600, batch_size=1)
            assert rep.committed_docs_examined <= 1
            seen_degraded.update(rep.degraded_documents_detected)

        assert seen_degraded.issuperset(set(doc_ids))
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()


def test_flow_c_ambiguous_commit_verification_and_incomplete_page_coverage(tmp_path: Path) -> None:
    cfg, storage = _make_settings_and_storage(tmp_path)
    _check_postgres_reachable(cfg)
    engine = create_db_engine(cfg)
    session_factory = create_session_factory(engine)
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        # 1. Flow C ambiguous commit: Tx C commits repair pointer + preserves corpus job ID,
        # simulated commit ack failure triggers fresh verification -> succeeds cleanly!
        _, doc1_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        orig_job_id = uuid.uuid4()
        repair_job_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=orig_job_id,
                    source_document_id=doc1_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        _seed_derived_corpus(
            session_factory,
            storage,
            doc_id=doc1_id,
            job_id=orig_job_id,
            page_count=2,
            stage_valid_previews=False,
            mark_status=ProcessingStatus.COMPLETED,
        )
        with session_factory() as s:
            d1 = s.get(SourceDocument, doc1_id)
            assert d1 is not None
            d1.processing_status = ProcessingStatus.DEGRADED.value
            s.add(
                IngestionJob(
                    id=repair_job_id,
                    source_document_id=doc1_id,
                    attempt_number=2,
                    job_type=IngestionJobType.PREVIEW_REPAIR.value,
                    status=IngestionJobStatus.PENDING.value,
                )
            )
            s.commit()

        class _FlowCAckLostFactory:
            def __init__(self) -> None:
                self.tx_index = 0

            def __call__(self) -> Any:
                self.tx_index += 1
                real_sess = session_factory()
                if self.tx_index == 2:
                    orig_commit = real_sess.commit

                    def _flaky_commit() -> None:
                        orig_commit()
                        raise OperationalError("COMMIT", {}, Exception("flow c ack lost"))

                    real_sess.commit = _flaky_commit  # type: ignore[method-assign]
                return real_sess

        lock1 = storage.acquire_job_lock(repair_job_id)
        try:
            executor = SingleJobExecutor(
                session_factory=_FlowCAckLostFactory(),  # type: ignore[arg-type]
                storage=storage,
                processor=NoOpPlaceholderProcessor(),
                lease_duration_seconds=60,
                heartbeat_interval_seconds=20,
                enable_heartbeat=False,
            )
            outcome = executor.execute_job(job_id=repair_job_id, worker_id="w-fc", job_lock=lock1)
        finally:
            lock1.release()

        assert outcome.status == "completed"
        with session_factory() as s:
            d1 = s.get(SourceDocument, doc1_id)
            j_rep = s.get(IngestionJob, repair_job_id)
            assert d1 is not None and j_rep is not None
            assert j_rep.status == IngestionJobStatus.COMPLETED.value
            assert d1.processing_status == ProcessingStatus.COMPLETED.value
            assert d1.active_ingestion_job_id == orig_job_id
            assert d1.active_preview_generation == str(repair_job_id)

        # 2. Committed doc with partial DocumentPage records ({1, 2} when page_count=3)
        # even with valid PNGs for all 3 pages MUST be flagged DEGRADED by reconciliation!
        _, doc2_id, _ = _seed_doc_and_job(
            session_factory,
            storage,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            create_job=False,
        )
        job2_id = uuid.uuid4()
        with session_factory() as s:
            now_ts = datetime.now(UTC)
            s.add(
                IngestionJob(
                    id=job2_id,
                    source_document_id=doc2_id,
                    attempt_number=1,
                    job_type=IngestionJobType.INITIAL_INGESTION.value,
                    status=IngestionJobStatus.COMPLETED.value,
                    started_at=now_ts - timedelta(seconds=10),
                    completed_at=now_ts,
                )
            )
            s.commit()
        page_ids = _seed_derived_corpus(
            session_factory,
            storage,
            doc_id=doc2_id,
            job_id=job2_id,
            page_count=3,
            stage_valid_previews=True,
        )
        # Delete page 3 row so DocumentPage records cover only {1, 2} of page_count=3.
        with session_factory() as s:
            s.execute(
                text("DELETE FROM studyreg.document_pages WHERE id = :pid"),
                {"pid": page_ids[2]},
            )
            s.commit()

        with ReconciliationService(
            session_factory=session_factory, storage=storage, settings=cfg
        ) as rec:
            report = rec.run_once(dry_run=False, grace_seconds=3600, batch_size=50)
            assert doc2_id in report.degraded_documents_detected

        with session_factory() as s:
            d2 = s.get(SourceDocument, doc2_id)
            assert d2 is not None and d2.processing_status == ProcessingStatus.DEGRADED.value

        # 3. Custom processor missing middle page rejected BEFORE Tx C cleanly!
        _, doc3_id, job3_id = _seed_doc_and_job(
            session_factory, storage, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids
        )
        assert job3_id is not None

        class _MissingMiddleProc:
            def process(
                self, context: JobExecutionContext, *, storage: LocalDocumentStorage
            ) -> ProcessorExecutionResult:
                specs = []
                for p in (1, 3):
                    staged = storage.stage_page_preview(
                        context.job_id,
                        p,
                        build_minimal_valid_png_bytes(),
                        job_lock=context.job_lock,
                        require_png_header=True,
                    )
                    gen = storage.promote_staged_page_preview(
                        source_document_id=context.source_document_id,
                        job_id=context.job_id,
                        page_number=p,
                        expected_sha256=staged.sha256,
                        job_lock=context.job_lock,
                    )
                    specs.append(StagedPageSpec(p, gen.sha256, gen.size_bytes))
                return ProcessorExecutionResult(
                    target_status=ProcessingStatus.COMPLETED,
                    page_count=3,
                    promoted_pages=tuple(specs),
                )

        w3 = IngestionWorker(
            session_factory=session_factory,
            storage=storage,
            processor=_MissingMiddleProc(),
            settings=cfg,
            enable_heartbeat=False,
        )
        out3 = w3.run_once(max_jobs=1).outcomes[0]
        assert out3.status == "failed"
        assert out3.error_code == "INCOMPLETE_PAGE_COVERAGE"
        with session_factory() as s:
            d3 = s.get(SourceDocument, doc3_id)
            assert d3 is not None and d3.processing_status == ProcessingStatus.FAILED.value
            assert d3.active_preview_generation is None
    finally:
        _cleanup_records(session_factory, reg_ids=reg_ids, ver_ids=ver_ids, doc_ids=doc_ids)
        engine.dispose()
