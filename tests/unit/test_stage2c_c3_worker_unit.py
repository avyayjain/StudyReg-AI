"""Unit tests for Stage 2C-C3 worker controls, retry classification, and storage helpers."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import scripts.reconcile_storage as reconcile_cli
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from studyreg.config import Settings
from studyreg.models import (
    DocumentType,
    ExtractionMethod,
    IngestionJobType,
    ProcessingStatus,
    SourceDocument,
)
from studyreg.services.exceptions import LeaseOwnershipError
from studyreg.storage import (
    PNG_MAGIC_HEADER,
    ChecksumMismatchError,
    DryRunLockStatus,
    InvalidUploadError,
    LocalDocumentStorage,
    acquire_job_sentinel_lock,
    build_minimal_valid_png_bytes,
    validate_png_file,
)
from studyreg.storage.schemas import DEFAULT_MAX_UPLOAD_BYTES
from studyreg.worker import (
    PERMANENT_INGESTION_ERROR_CODES,
    ContentionBackoffTracker,
    DerivedPageRecord,
    InvalidJobDocumentStateError,
    JobExecutionContext,
    LeaseHeartbeatController,
    NoOpPlaceholderProcessor,
    ProcessorExecutionError,
    ProcessorExecutionResult,
    ReconciliationService,
    SingleJobExecutor,
    StagedPageSpec,
    is_retryable_error_code,
    validate_job_document_preconditions,
)


def _settings_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "_env_file": None,
        "SECRET_KEY": "unit-test-secret-value-not-used-in-prod",
        "DATABASE_PASS": "unit-test-app-pass",
        "MIGRATION_PASS": "unit-test-mig-pass",
    }
    base.update(overrides)
    return base


def _make_storage(tmp_path: Path) -> LocalDocumentStorage:
    return LocalDocumentStorage(
        data_dir=tmp_path / "data",
        document_storage_dir=tmp_path / "data" / "documents",
        temp_storage_dir=tmp_path / "data" / "temp",
        max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
    )


def _dummy_doc(
    *,
    processing_status: ProcessingStatus = ProcessingStatus.PENDING,
    committed: bool = False,
    last_committed_status: str | None = None,
) -> SourceDocument:
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4() if committed else None
    committed_status = (
        last_committed_status
        if last_committed_status is not None
        else (ProcessingStatus.COMPLETED.value if committed else None)
    )
    return SourceDocument(
        id=doc_id,
        regulation_version_id=uuid.uuid4(),
        language="de",
        document_type=DocumentType.ORIGINAL.value,
        original_filename="spo.pdf",
        storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
        sha256_checksum="a" * 64,
        page_count=2 if committed else None,
        processing_status=processing_status.value,
        active_ingestion_job_id=job_id,
        last_committed_status=committed_status,
        active_preview_generation=str(job_id) if job_id is not None else None,
    )


def test_import_symmetry_between_worker_and_services() -> None:
    import studyreg.services as services_pkg
    import studyreg.worker as worker_pkg

    assert services_pkg.RetryAllocationService is worker_pkg.RetryAllocationService


def test_reconciliation_settings_defaults_bounds_and_bool_rejection() -> None:
    cfg = Settings(**_settings_kwargs())
    assert cfg.RECONCILIATION_GRACE_SECONDS == 3600
    assert cfg.RECONCILIATION_BATCH_SIZE == 100

    with pytest.raises(ValidationError):
        Settings(**_settings_kwargs(RECONCILIATION_GRACE_SECONDS=True))
    with pytest.raises(ValidationError):
        Settings(**_settings_kwargs(RECONCILIATION_BATCH_SIZE=False))
    with pytest.raises(ValidationError):
        Settings(**_settings_kwargs(RECONCILIATION_GRACE_SECONDS=0))
    with pytest.raises(ValidationError):
        Settings(**_settings_kwargs(RECONCILIATION_BATCH_SIZE=1001))


def test_preconditions_validate_flows_strictly_by_job_type() -> None:
    pending_doc = _dummy_doc(processing_status=ProcessingStatus.PENDING, committed=False)
    processing_doc = _dummy_doc(processing_status=ProcessingStatus.PROCESSING, committed=False)
    committed_doc = _dummy_doc(processing_status=ProcessingStatus.COMPLETED, committed=True)
    degraded_doc = _dummy_doc(
        processing_status=ProcessingStatus.DEGRADED,
        committed=True,
        last_committed_status=ProcessingStatus.PARTIAL.value,
    )

    assert (
        validate_job_document_preconditions(
            IngestionJobType.INITIAL_INGESTION, pending_doc, phase="claim"
        )
        == IngestionJobType.INITIAL_INGESTION
    )
    assert (
        validate_job_document_preconditions(
            IngestionJobType.INITIAL_INGESTION, processing_doc, phase="commit"
        )
        == IngestionJobType.INITIAL_INGESTION
    )

    with pytest.raises(InvalidJobDocumentStateError):
        validate_job_document_preconditions(
            IngestionJobType.INITIAL_INGESTION, committed_doc, phase="claim"
        )

    assert (
        validate_job_document_preconditions(
            IngestionJobType.REINGESTION, committed_doc, phase="claim"
        )
        == IngestionJobType.REINGESTION
    )
    assert (
        validate_job_document_preconditions(
            IngestionJobType.REINGESTION, degraded_doc, phase="retry"
        )
        == IngestionJobType.REINGESTION
    )
    with pytest.raises(InvalidJobDocumentStateError):
        validate_job_document_preconditions(
            IngestionJobType.REINGESTION, pending_doc, phase="claim"
        )

    # Flow C requires committed corpus AND current status == DEGRADED.
    assert (
        validate_job_document_preconditions(
            IngestionJobType.PREVIEW_REPAIR, degraded_doc, phase="claim"
        )
        == IngestionJobType.PREVIEW_REPAIR
    )
    degraded_completed = _dummy_doc(
        processing_status=ProcessingStatus.DEGRADED,
        committed=True,
        last_committed_status=ProcessingStatus.COMPLETED.value,
    )
    assert (
        validate_job_document_preconditions(
            IngestionJobType.PREVIEW_REPAIR, degraded_completed, phase="claim"
        )
        == IngestionJobType.PREVIEW_REPAIR
    )

    partial_doc = _dummy_doc(
        processing_status=ProcessingStatus.PARTIAL,
        committed=True,
        last_committed_status=ProcessingStatus.PARTIAL.value,
    )
    for invalid_doc in (pending_doc, committed_doc, partial_doc):
        with pytest.raises(InvalidJobDocumentStateError):
            validate_job_document_preconditions(
                IngestionJobType.PREVIEW_REPAIR, invalid_doc, phase="claim"
            )

    # Partially populated committed-corpus pointers must be rejected across flows.
    broken_doc = _dummy_doc(processing_status=ProcessingStatus.DEGRADED, committed=True)
    broken_doc.active_preview_generation = None
    with pytest.raises(InvalidJobDocumentStateError):
        validate_job_document_preconditions(
            IngestionJobType.PREVIEW_REPAIR, broken_doc, phase="claim"
        )


def test_retry_error_classification() -> None:
    for permanent_code in PERMANENT_INGESTION_ERROR_CODES:
        assert is_retryable_error_code(permanent_code) is False

    assert is_retryable_error_code("WORKER_LEASE_EXPIRED") is True
    assert is_retryable_error_code("PROCESSOR_EXECUTION_ERROR") is True
    assert is_retryable_error_code(None) is True

    perm_err = ProcessorExecutionError("Bad PDF", retryable=False)
    assert perm_err.retryable is False
    assert is_retryable_error_code(perm_err.error_code) is False


def test_contention_backoff_tracker_bounded_eviction_and_expiry() -> None:
    now = 100.0
    tracker = ContentionBackoffTracker(
        max_size=2,
        base_delay_seconds=2.0,
        max_delay_seconds=5.0,
        clock=lambda: now,
    )
    id1, id2, id3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    d1 = tracker.record_contention(id1)
    assert d1 == 2.0
    assert tracker.is_cooling_down(id1) is True

    d1_second = tracker.record_contention(id1)
    assert d1_second == 4.0
    d1_third = tracker.record_contention(id1)
    assert d1_third == 5.0  # capped at max_delay_seconds

    tracker.record_contention(id2)
    assert len(tracker) == 2
    tracker.record_contention(id3)
    assert len(tracker) == 2
    assert tracker.is_cooling_down(id1) is False

    now += 10.0
    assert tracker.is_cooling_down(id2) is False
    assert tracker.is_cooling_down(id3) is False


def test_job_execution_context_signals_and_heartbeat_loss(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    job_id = uuid.uuid4()
    lock = storage.acquire_job_lock(job_id)
    try:
        ctx = JobExecutionContext(
            job_id=job_id,
            source_document_id=uuid.uuid4(),
            job_type=IngestionJobType.INITIAL_INGESTION,
            worker_id="worker-1",
            attempt_number=1,
            source_storage_key="documents/v/doc.pdf",
            source_sha256="b" * 64,
            initial_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            job_lock=lock,
        )
        ctx.check_active_or_raise()

        fake_lease_service = MagicMock()
        new_expiry = datetime.now(UTC) + timedelta(minutes=10)
        fake_lease_service.renew_job_lease.return_value = MagicMock(lease_expires_at=new_expiry)
        fake_session_factory = MagicMock()

        controller = LeaseHeartbeatController(
            session_factory=fake_session_factory,
            lease_service=fake_lease_service,
            context=ctx,
            heartbeat_interval_seconds=0.05,
            lease_duration_seconds=300,
        )
        assert controller.renew_once() is True
        assert controller.renewal_count == 1
        assert ctx.latest_lease_expires_at == new_expiry

        # Transient DB error must not mark ownership lost.
        fake_lease_service.renew_job_lease.side_effect = OperationalError("stmt", {}, Exception())
        assert controller.renew_once() is False
        assert ctx.is_ownership_lost is False

        # LeaseOwnershipError must immediately mark ownership lost.
        fake_lease_service.renew_job_lease.side_effect = LeaseOwnershipError(
            "Expired", error_code="LEASE_EXPIRED"
        )
        assert controller.renew_once() is False
        assert ctx.is_ownership_lost is True
        assert ctx.should_abort is True
        with pytest.raises(LeaseOwnershipError):
            ctx.check_active_or_raise()
    finally:
        lock.release()


def test_storage_listing_and_preview_inspection_helpers(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    # Scratch directories: canonical UUID dir vs non-UUID dir.
    job_id = uuid.uuid4()
    job_lock = storage.acquire_job_lock(job_id)
    try:
        storage.create_job_scratch(job_id, job_lock=job_lock)
        staged_png = storage.stage_page_preview(
            job_id,
            1,
            build_minimal_valid_png_bytes(),
            job_lock=job_lock,
            require_png_header=True,
        )
        bad_dir = tmp_path / "data" / "temp" / "jobs" / "not-a-uuid"
        bad_dir.mkdir(parents=True, exist_ok=True)
        scratch_entries = storage.list_job_scratch_entries()
        assert [entry[0] for entry in scratch_entries] == [job_id]

        # Generation listing + inspect_preview_generation_page corruption detection.
        doc_id = uuid.uuid4()
        gen = storage.promote_staged_page_preview(
            source_document_id=doc_id,
            job_id=job_id,
            page_number=1,
            expected_sha256=staged_png.sha256,
            job_lock=job_lock,
        )
        gens = storage.list_preview_generations()
        assert len(gens) == 1 and gens[0][0] == doc_id and gens[0][1] == job_id

        ok = storage.inspect_preview_generation_page(doc_id, job_id, 1, expected_sha256=gen.sha256)
        assert ok.exists is True and ok.is_valid_png is True and ok.checksum_matches is True

        wrong_sha = storage.inspect_preview_generation_page(
            doc_id, job_id, 1, expected_sha256="f" * 64
        )
        assert wrong_sha.exists is True and wrong_sha.checksum_matches is False

        # Corrupt header directly on disk and inspect.
        page_path = (
            tmp_path
            / "data"
            / "pages"
            / str(doc_id)
            / "generations"
            / str(job_id)
            / "page_0001.png"
        )
        page_path.write_bytes(b"NOT_A_PNG")
        corrupt = storage.inspect_preview_generation_page(doc_id, job_id, 1)
        assert corrupt.exists is True and corrupt.is_valid_png is False

        missing = storage.inspect_preview_generation_page(doc_id, job_id, 2)
        assert missing.exists is False and missing.is_valid_png is False
    finally:
        job_lock.release()

    # Held upload lock blocks try_cleanup_staged_payload without raising.
    upload_id = uuid.uuid4()
    with storage.create_staging_session(upload_id) as sess:
        sess.write_chunk(b"%PDF-1.7\nhello")
        sess.finalize()
        listed = storage.list_staged_upload_entries()
        assert [u[0] for u in listed] == [upload_id]
        assert storage.try_cleanup_staged_payload(upload_id) is None

    assert storage.try_cleanup_staged_payload(upload_id) is True
    assert storage.list_staged_upload_entries() == []


def test_cross_thread_lock_acquisition_respects_sentinel_exclusion(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    job_id = uuid.uuid4()

    held = acquire_job_sentinel_lock(tmp_path / "data" / "temp", job_id)
    results: list[bool] = []

    def _probe() -> None:
        contended = storage.try_acquire_job_lock(job_id)
        results.append(contended is None)
        if contended is not None:
            contended.release()

    try:
        t = threading.Thread(target=_probe)
        t.start()
        t.join(timeout=5.0)
        assert results == [True]
    finally:
        held.release()

    acquired_after = storage.try_acquire_job_lock(job_id)
    assert acquired_after is not None
    acquired_after.release()


def test_noop_placeholder_processor_validates_missing_or_corrupt_pdf(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    lock = storage.acquire_job_lock(job_id)
    try:
        storage.create_job_scratch(job_id, job_lock=lock)
        ctx = JobExecutionContext(
            job_id=job_id,
            source_document_id=doc_id,
            job_type=IngestionJobType.INITIAL_INGESTION,
            worker_id="worker-unit",
            attempt_number=1,
            source_storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
            source_sha256="a" * 64,
            initial_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            job_lock=lock,
        )
        proc = NoOpPlaceholderProcessor()
        with pytest.raises(ProcessorExecutionError) as exc_info:
            proc.process(ctx, storage=storage)
        assert exc_info.value.error_code == "SOURCE_PDF_MISSING"
        assert exc_info.value.retryable is False
    finally:
        lock.release()


def test_reconcile_storage_cli_parser_accepts_dry_run_flags() -> None:
    args = reconcile_cli.build_parser().parse_args(
        ["--dry-run", "--grace-seconds", "120", "--batch-size", "25"]
    )
    assert args.dry_run is True
    assert args.grace_seconds == 120
    assert args.batch_size == 25
    assert os.path.basename(reconcile_cli.__file__) == "reconcile_storage.py"
    assert time.time() > 0


def test_real_png_generation_and_structural_validation_rejects_corrupt_inputs(
    tmp_path: Path,
) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    valid_png = build_minimal_valid_png_bytes()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    lock = storage.acquire_job_lock(job_id)

    try:
        # 1. Valid minimal PNG promotes and passes structural inspection.
        staged_ok = storage.stage_page_preview(
            job_id, 1, valid_png, job_lock=lock, require_png_header=True
        )
        promoted = storage.promote_staged_page_preview(
            source_document_id=doc_id,
            job_id=job_id,
            page_number=1,
            expected_sha256=staged_ok.sha256,
            job_lock=lock,
        )
        assert validate_png_file(
            tmp_path
            / "data"
            / "pages"
            / str(doc_id)
            / "generations"
            / str(job_id)
            / "page_0001.png"
        )
        insp = storage.inspect_preview_generation_page(
            doc_id, job_id, 1, expected_sha256=promoted.sha256
        )
        assert insp.is_valid_png is True and insp.checksum_matches is True

        # 2. Existing page cannot be overwritten.
        with pytest.raises(InvalidUploadError) as dup_exc:
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=1,
                expected_sha256=staged_ok.sha256,
                job_lock=lock,
            )
        assert dup_exc.value.error_code == "GENERATION_PAGE_EXISTS"

        # 3. Checksum mismatch rejected cleanly.
        with pytest.raises(ChecksumMismatchError):
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=1,
                expected_sha256="0" * 64,
                job_lock=lock,
            )

        # 4. PNG signature followed by arbitrary text rejected at promotion AND inspection.
        fake_sig_text = PNG_MAGIC_HEADER + b"arbitrary non-png text payload"
        staged_fake = storage.stage_page_preview(
            job_id, 2, fake_sig_text, job_lock=lock, require_png_header=False
        )
        with pytest.raises(InvalidUploadError) as fake_exc:
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=2,
                expected_sha256=staged_fake.sha256,
                job_lock=lock,
            )
        assert fake_exc.value.error_code == "INVALID_PNG_HEADER"

        # 5. Truncated PNG rejected at promotion.
        truncated = valid_png[:-12]
        staged_trunc = storage.stage_page_preview(
            job_id, 3, truncated, job_lock=lock, require_png_header=False
        )
        with pytest.raises(InvalidUploadError) as trunc_exc:
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=3,
                expected_sha256=staged_trunc.sha256,
                job_lock=lock,
            )
        assert trunc_exc.value.error_code == "INVALID_PNG_HEADER"

        # 6. Trailing bytes after IEND rejected too.
        trailing = valid_png + b"extra"
        staged_trail = storage.stage_page_preview(
            job_id, 4, trailing, job_lock=lock, require_png_header=False
        )
        with pytest.raises(InvalidUploadError):
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=4,
                expected_sha256=staged_trail.sha256,
                job_lock=lock,
            )
    finally:
        lock.release()


def _snapshot_tree(root: Path) -> set[tuple[str, bool, int]]:
    if not root.exists():
        return set()
    items: set[tuple[str, bool, int]] = set()
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        items.add((rel, p.is_dir(), p.stat().st_size if p.is_file() else 0))
    return items


def test_dry_run_is_strictly_read_only_without_or_with_sentinels(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    # 1. Missing roots: dry-run must not even mkdir data/temp/pages!
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    reconciler = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    reconciler.run_once(dry_run=True, grace_seconds=0, batch_size=10)
    assert not (tmp_path / "data").exists()

    # 2. Existing orphan without sentinel -> zero sentinels created; flagged contended.
    orphan_no_sentinel = uuid.uuid4()
    orphan_dir = tmp_path / "data" / "temp" / "jobs" / str(orphan_no_sentinel) / "ocr_scratch"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    snap_before = _snapshot_tree(tmp_path / "data")

    mutating_spies = (
        "cleanup_job_scratch",
        "cleanup_unreferenced_preview_generation",
        "try_cleanup_staged_payload",
        "try_acquire_job_lock",
        "try_acquire_upload_lock",
    )
    originals = {name: getattr(storage, name) for name in mutating_spies}
    for name in mutating_spies:
        setattr(storage, name, MagicMock(side_effect=AssertionError(f"{name} called in dry-run")))

    try:
        report_no_sentinel = reconciler.run_once(
            dry_run=True, grace_seconds=0, batch_size=10, now_epoch=time.time() + 100
        )
        assert _snapshot_tree(tmp_path / "data") == snap_before
        assert orphan_no_sentinel in report_no_sentinel.scratch_skipped_contended
        assert report_no_sentinel.scratch_cleaned == ()
        assert not (tmp_path / "data" / "temp" / "jobs" / f"{orphan_no_sentinel}.lock").exists()

        # 3. With existing sentinel: probe distinguishes uncontended vs contended without O_CREAT.
        reconciler.reset_cursors()
        sentinel_path = tmp_path / "data" / "temp" / "jobs" / f"{orphan_no_sentinel}.lock"
        sentinel_path.write_bytes(b"")
        snap_with_sentinel = _snapshot_tree(tmp_path / "data")

        assert (
            storage.probe_job_lock_read_only(orphan_no_sentinel)
            == DryRunLockStatus.UNCONTENDED_EXISTING
        )
        report_with_sentinel = reconciler.run_once(
            dry_run=True, grace_seconds=0, batch_size=10, now_epoch=time.time() + 100
        )
        assert _snapshot_tree(tmp_path / "data") == snap_with_sentinel
        assert orphan_no_sentinel in report_with_sentinel.scratch_cleaned
    finally:
        for name, orig in originals.items():
            setattr(storage, name, orig)


def test_bounded_reconciliation_handles_many_entries_across_passes_without_starvation(
    tmp_path: Path,
) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    # Create 220 orphan scratch dirs: first 60 contended (locks held), remaining 160 aged & free,
    # plus verify only <= batch_size entries are examined per pass.
    total = 220
    contended_count = 60
    all_ids = [uuid.uuid4() for _ in range(total)]
    held_locks = []
    now_future = time.time() + 7200

    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    for idx, jid in enumerate(all_ids):
        (jobs_root / str(jid)).mkdir(parents=True, exist_ok=True)
        if idx < contended_count:
            held_locks.append(storage.acquire_job_lock(jid))

    try:
        session_factory = MagicMock()
        session_factory.return_value.__enter__.return_value = MagicMock()
        reconciler = ReconciliationService(
            session_factory=session_factory,
            storage=storage,
            job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
            doc_repo=MagicMock(
                get_by_id=MagicMock(return_value=None),
                list_committed_documents=MagicMock(return_value=[]),
            ),
            intent_repo=MagicMock(
                list_expired_leases=MagicMock(return_value=[]),
                get_by_id=MagicMock(return_value=None),
            ),
            lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
        )

        cleaned_total: set[uuid.UUID] = set()
        try:
            for _ in range(10):
                report = reconciler.run_once(
                    dry_run=False,
                    grace_seconds=60,
                    batch_size=50,
                    now_epoch=now_future,
                )
                assert report.scratch_examined <= 200
                cleaned_total.update(report.scratch_cleaned)

            # All 160 uncontended orphans cleaned across bounded passes despite 60 contended ones.
            assert cleaned_total == set(all_ids[contended_count:])
            assert len([d for d in jobs_root.iterdir() if d.is_dir()]) == contended_count

            # Release one contended lock + add new aged orphan -> wraparound sees both.
            held_locks[0].release()
            released_id = all_ids[0]
            new_orphan_id = uuid.uuid4()
            (jobs_root / str(new_orphan_id)).mkdir(parents=True, exist_ok=True)

            post_cleaned: set[uuid.UUID] = set()
            for _ in range(5):
                r = reconciler.run_once(
                    dry_run=False,
                    grace_seconds=60,
                    batch_size=30,
                    now_epoch=now_future,
                )
                assert r.scratch_examined <= 120
                post_cleaned.update(r.scratch_cleaned)

            assert released_id in post_cleaned
            assert new_orphan_id in post_cleaned
        finally:
            reconciler.close()
    finally:
        for lk in held_locks:
            lk.release()


def test_bounded_reconciliation_does_not_full_scan_recent_entries(tmp_path: Path) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    for _ in range(600):
        (jobs_root / str(uuid.uuid4())).mkdir(parents=True, exist_ok=True)

    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    reconciler = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    try:
        report = reconciler.run_once(dry_run=False, grace_seconds=3600, batch_size=25)
        assert report.scratch_examined == 25
        assert len(report.scratch_skipped_grace) == 25
        assert report.scratch_cleaned == ()
    finally:
        reconciler.close()


def test_bounded_scanner_exceeding_20000_entries_without_rescanning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove >20,000 entries advance in O(budget) per pass using ONE scandir stream."""
    from studyreg.storage import scanning as scanning_mod

    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)

    total_items = 20_500
    prefix_active = 15_000
    prefix_contended = 3_000
    synthetic_ids = [uuid.uuid4() for _ in range(total_items)]
    old_mtime = time.time() - 7200

    class _FakeStat:
        def __init__(self, mtime: float) -> None:
            self.st_mtime = mtime

    class _FakeEntry:
        def __init__(self, name: str, path: Path) -> None:
            self.name = name
            self.path = str(path)

        def is_symlink(self) -> bool:
            return False

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return True

        def stat(self, *, follow_symlinks: bool = True) -> _FakeStat:
            return _FakeStat(old_mtime)

    scandir_opens = 0
    total_next_calls = 0

    class _SpyScandir:
        def __init__(self, entries: list[_FakeEntry]) -> None:
            self._entries = entries
            self._idx = 0
            self.closed = False

        def __enter__(self) -> _SpyScandir:
            return self

        def __exit__(self, *args: object) -> None:
            self.close()

        def __iter__(self) -> _SpyScandir:
            return self

        def __next__(self) -> _FakeEntry:
            nonlocal total_next_calls
            if self._idx >= len(self._entries):
                raise StopIteration
            item = self._entries[self._idx]
            self._idx += 1
            total_next_calls += 1
            return item

        def close(self) -> None:
            self.closed = True

    active_set = set(synthetic_ids[:prefix_active])
    contended_set = set(synthetic_ids[prefix_active : prefix_active + prefix_contended])

    def _spy_scandir(path: Path) -> _SpyScandir:
        nonlocal scandir_opens
        if Path(path) == jobs_root:
            scandir_opens += 1
            return _SpyScandir(
                [_FakeEntry(str(jid), jobs_root / str(jid)) for jid in synthetic_ids]
            )
        return _SpyScandir([])

    monkeypatch.setattr(scanning_mod.os, "scandir", _spy_scandir)
    monkeypatch.setattr(scanning_mod.os, "lstat", lambda _p: _FakeStat(old_mtime))

    cleaned_ids: set[uuid.UUID] = set()
    storage.try_acquire_job_lock = (  # type: ignore[method-assign]
        lambda jid: None if jid in contended_set else MagicMock(release=lambda: None)
    )
    storage.cleanup_job_scratch = (  # type: ignore[method-assign]
        lambda jid, job_lock=None: cleaned_ids.add(jid) or True
    )

    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    reconciler = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(
            get_by_id=MagicMock(
                side_effect=lambda _s, jid, populate_existing=True: (
                    MagicMock(status="processing") if jid in active_set else None
                )
            )
        ),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    try:
        passes = 0
        while True:
            passes += 1
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=500,
                entry_budget=500,
                now_epoch=time.time(),
            )
            assert rep.scratch_examined <= 500
            if reconciler._scratch_cursor._iterator is None:  # noqa: SLF001
                break
            assert passes < 60

        # Tail entries past 20,000 were reached WITHOUT resetting or re-traversing from start!
        assert scandir_opens == 1
        assert total_next_calls == total_items
        assert cleaned_ids == set(synthetic_ids[prefix_active + prefix_contended :])
    finally:
        reconciler.close()


def test_bounded_nested_generations_and_subtree_work_accounting(tmp_path: Path) -> None:
    """Verify nested generations + subtrees obey entry_budget and advance deterministically."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    doc_id = uuid.uuid4()
    gen_ids = [uuid.uuid4() for _ in range(12)]
    gens_root = tmp_path / "data" / "pages" / str(doc_id) / "generations"
    valid_png = build_minimal_valid_png_bytes()
    for gid in gen_ids:
        gdir = gens_root / str(gid)
        gdir.mkdir(parents=True, exist_ok=True)
        (gdir / "page_0001.png").write_bytes(valid_png)

    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    reconciler = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    try:
        cleaned_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for _ in range(10):
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=0,
                batch_size=3,
                entry_budget=6,
                now_epoch=time.time() + 100,
            )
            assert rep.generations_examined <= 6
            cleaned_pairs.update(rep.generations_cleaned)
            if not cleaned_pairs and rep.generations_examined == 0:
                break
        assert len(cleaned_pairs) == 12
    finally:
        reconciler.close()


def test_pre_commit_page_coverage_rejects_missing_duplicate_and_out_of_range_pages(
    tmp_path: Path,
) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    valid_png = build_minimal_valid_png_bytes()

    lock = storage.acquire_job_lock(job_id)
    specs_by_page: dict[int, StagedPageSpec] = {}
    try:
        for p in (1, 2, 3):
            staged = storage.stage_page_preview(
                job_id, p, valid_png, job_lock=lock, require_png_header=True
            )
            gen = storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=p,
                expected_sha256=staged.sha256,
                job_lock=lock,
            )
            specs_by_page[p] = StagedPageSpec(p, gen.sha256, gen.size_bytes)

        ctx = JobExecutionContext(
            job_id=job_id,
            source_document_id=doc_id,
            job_type=IngestionJobType.INITIAL_INGESTION,
            worker_id="w-cov",
            attempt_number=1,
            source_storage_key=f"documents/{uuid.uuid4()}/{doc_id}.pdf",
            source_sha256="a" * 64,
            initial_lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            job_lock=lock,
        )
        executor = SingleJobExecutor(
            session_factory=MagicMock(),
            storage=storage,
            processor=NoOpPlaceholderProcessor(),
            lease_duration_seconds=300,
            heartbeat_interval_seconds=60,
            enable_heartbeat=False,
        )
        full_records = tuple(
            DerivedPageRecord(page_number=p, extraction_method=ExtractionMethod.PENDING)
            for p in (1, 2, 3)
        )

        # Complete {1, 2, 3} passes!
        executor._verify_generation_pre_commit(  # noqa: SLF001
            ctx,
            ProcessorExecutionResult(
                target_status=ProcessingStatus.COMPLETED,
                page_count=3,
                promoted_pages=(specs_by_page[1], specs_by_page[2], specs_by_page[3]),
                page_records=full_records,
            ),
        )

        # Missing middle page, missing final page, duplicate, zero/out-of-range fail cleanly!
        bad_promoted_cases = [
            (specs_by_page[1], specs_by_page[3]),  # missing middle page 2
            (specs_by_page[1], specs_by_page[2]),  # missing final page 3
            (specs_by_page[1], specs_by_page[1], specs_by_page[2]),  # duplicate
            (
                StagedPageSpec(0, specs_by_page[1].sha256, specs_by_page[1].size_bytes),
                specs_by_page[1],
            ),
            (
                specs_by_page[1],
                specs_by_page[2],
                StagedPageSpec(4, specs_by_page[3].sha256, specs_by_page[3].size_bytes),
            ),
        ]
        for bad_specs in bad_promoted_cases:
            with pytest.raises(ProcessorExecutionError) as exc_info:
                executor._verify_generation_pre_commit(  # noqa: SLF001
                    ctx,
                    ProcessorExecutionResult(
                        target_status=ProcessingStatus.COMPLETED,
                        page_count=3,
                        promoted_pages=bad_specs,
                        page_records=full_records,
                    ),
                )
            assert exc_info.value.error_code == "INCOMPLETE_PAGE_COVERAGE"

        # Incomplete page_records for Flow A rejected before Transaction C!
        with pytest.raises(ProcessorExecutionError) as rec_exc:
            executor._verify_generation_pre_commit(  # noqa: SLF001
                ctx,
                ProcessorExecutionResult(
                    target_status=ProcessingStatus.COMPLETED,
                    page_count=3,
                    promoted_pages=(specs_by_page[1], specs_by_page[2], specs_by_page[3]),
                    page_records=full_records[:2],
                ),
            )
        assert rec_exc.value.error_code == "INCOMPLETE_PAGE_COVERAGE"
    finally:
        lock.release()


def _install_scandir_instrument(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Wrap `scanning.os.scandir` tracking scanner vs total opens, yields, and active handles."""
    import sys
    from collections import defaultdict

    from studyreg.storage import scanning as scanning_mod

    real_scandir = os.scandir
    metrics: dict[str, Any] = {
        "opens_by_path": defaultdict(int),
        "scanner_opens_by_path": defaultdict(int),
        "scanner_open_attempts_by_path": defaultdict(int),
        "scanner_yields_by_path": defaultdict(int),
        "yields_by_path": defaultdict(int),
        "open_count": 0,
        "close_count": 0,
    }

    class _WrappedScandir:
        def __init__(
            self,
            target: Path,
            real_it: os.ScandirIterator[str],
            *,
            from_scanner: bool,
        ) -> None:
            self._key = str(Path(target).resolve())
            self._real_it = real_it
            self._from_scanner = from_scanner
            self._closed = False
            metrics["opens_by_path"][self._key] += 1
            if from_scanner:
                metrics["scanner_opens_by_path"][self._key] += 1
            metrics["open_count"] += 1

        def __enter__(self) -> _WrappedScandir:
            return self

        def __exit__(self, *args: object) -> None:
            self.close()

        def __iter__(self) -> _WrappedScandir:
            return self

        def __next__(self) -> os.DirEntry[str]:
            entry = next(self._real_it)
            metrics["yields_by_path"][self._key] += 1
            if self._from_scanner:
                metrics["scanner_yields_by_path"][self._key] += 1
            return entry

        def close(self) -> None:
            if not self._closed:
                self._closed = True
                metrics["close_count"] += 1
                self._real_it.close()

    def _wrapped(path: Path | str = ".") -> _WrappedScandir:
        target = Path(path)
        caller_file = sys._getframe(1).f_code.co_filename
        from_scanner = caller_file.endswith("scanning.py")
        if from_scanner:
            metrics["scanner_open_attempts_by_path"][str(target.resolve())] += 1
        return _WrappedScandir(
            target,
            real_scandir(target),
            from_scanner=from_scanner,
        )

    monkeypatch.setattr(scanning_mod.os, "scandir", _wrapped)
    return metrics


def test_resumable_scratch_subtree_completes_without_retraversal_and_reaches_siblings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)

    huge_job_id = uuid.uuid4()
    sibling_job_id = uuid.uuid4()
    old_mtime = time.time() - 7200

    huge_dir = jobs_root / str(huge_job_id)
    sub_ocr = huge_dir / "ocr_scratch"
    sub_pages = huge_dir / "pages_staging"
    sub_ocr.mkdir(parents=True)
    sub_pages.mkdir(parents=True)
    for idx in range(25):
        fp = sub_ocr / f"ocr_{idx:03d}.bin"
        fp.write_bytes(b"x")
        os.utime(fp, (old_mtime, old_mtime))
    for idx in range(10):
        fp = sub_pages / f"p_{idx:03d}.png"
        fp.write_bytes(b"y")
        os.utime(fp, (old_mtime, old_mtime))
    os.utime(sub_ocr, (old_mtime, old_mtime))
    os.utime(sub_pages, (old_mtime, old_mtime))
    os.utime(huge_dir, (old_mtime, old_mtime))

    sib_dir = jobs_root / str(sibling_job_id)
    sib_dir.mkdir(parents=True)
    os.utime(sib_dir, (old_mtime, old_mtime))

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()

    cleaned_history: list[tuple[uuid.UUID, ...]] = []
    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as reconciler:
        passes = 0
        all_cleaned: set[uuid.UUID] = set()
        while True:
            passes += 1
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=10,
                entry_budget=10,
            )
            assert rep.scratch_examined <= 10
            cleaned_history.append(rep.scratch_cleaned)
            all_cleaned.update(rep.scratch_cleaned)
            if huge_job_id not in all_cleaned:
                # Incomplete candidate must NEVER be removed mid-traversal.
                assert huge_dir.exists()
            if passes >= 12:
                break
            if (
                reconciler._scratch_cursor._iterator is None  # noqa: SLF001
                and reconciler._scratch_cursor._active_subtree is None  # noqa: SLF001
                and {huge_job_id, sibling_job_id}.issubset(all_cleaned)
            ):
                break

        assert passes >= 4
        assert all_cleaned == {huge_job_id, sibling_job_id}
        assert not huge_dir.exists()
        assert not sib_dir.exists()
        assert metrics["scanner_opens_by_path"][str(huge_dir.resolve())] == 1
        assert metrics["scanner_opens_by_path"][str(sub_ocr.resolve())] == 1
        assert metrics["scanner_opens_by_path"][str(sub_pages.resolve())] == 1
        assert metrics["scanner_yields_by_path"][str(sub_ocr.resolve())] == 25
        assert metrics["scanner_yields_by_path"][str(sub_pages.resolve())] == 10
        assert metrics["open_count"] == metrics["close_count"]

        # Verify large subtree with one recent nested file at tail is skipped under grace
        # after multi-pass traversal completes, while older sibling is cleaned.
        recent_huge_id = uuid.uuid4()
        old_sib2_id = uuid.uuid4()
        r_dir = jobs_root / str(recent_huge_id)
        r_dir.mkdir(parents=True)
        now_epoch = time.time()
        for idx in range(22):
            fp = r_dir / f"f_{idx:03d}.bin"
            fp.write_bytes(b"z")
            mtime = now_epoch if idx == 21 else (now_epoch - 7200)
            os.utime(fp, (mtime, mtime))
        os.utime(r_dir, (old_mtime, old_mtime))
        sib2_dir = jobs_root / str(old_sib2_id)
        sib2_dir.mkdir(parents=True)
        os.utime(sib2_dir, (old_mtime, old_mtime))

        reconciler.reset_cursors()
        cleaned2: set[uuid.UUID] = set()
        for _ in range(8):
            rep2 = reconciler.run_once(
                dry_run=False, grace_seconds=60, batch_size=8, entry_budget=8, now_epoch=now_epoch
            )
            assert rep2.scratch_examined <= 8
            cleaned2.update(rep2.scratch_cleaned)
        assert cleaned2 == {old_sib2_id}
        assert r_dir.exists()
        assert metrics["open_count"] == metrics["close_count"]


def test_resumable_generation_subtree_completes_without_retraversal_and_reaches_siblings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    doc1_id = uuid.uuid4()
    doc2_id = uuid.uuid4()
    huge_gen_id = uuid.uuid4()
    sib_gen_id = uuid.uuid4()
    doc2_gen_id = uuid.uuid4()
    valid_png = build_minimal_valid_png_bytes()

    huge_gen_dir = tmp_path / "data" / "pages" / str(doc1_id) / "generations" / str(huge_gen_id)
    sib_gen_dir = tmp_path / "data" / "pages" / str(doc1_id) / "generations" / str(sib_gen_id)
    doc2_gen_dir = tmp_path / "data" / "pages" / str(doc2_id) / "generations" / str(doc2_gen_id)
    for d in (huge_gen_dir, sib_gen_dir, doc2_gen_dir):
        d.mkdir(parents=True, exist_ok=True)
    for p in range(1, 33):
        (huge_gen_dir / f"page_{p:04d}.png").write_bytes(valid_png)
    (sib_gen_dir / "page_0001.png").write_bytes(valid_png)
    (doc2_gen_dir / "page_0001.png").write_bytes(valid_png)

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()

    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as reconciler:
        cleaned_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
        passes = 0
        now_future = time.time() + 7200
        while passes < 15:
            passes += 1
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=10,
                entry_budget=10,
                now_epoch=now_future,
            )
            assert rep.generations_examined <= 10
            cleaned_pairs.update(rep.generations_cleaned)
            if (doc1_id, huge_gen_id) not in cleaned_pairs:
                assert huge_gen_dir.exists()
            if len(cleaned_pairs) == 3:
                break

        assert cleaned_pairs == {
            (doc1_id, huge_gen_id),
            (doc1_id, sib_gen_id),
            (doc2_id, doc2_gen_id),
        }
        assert metrics["scanner_opens_by_path"][str(huge_gen_dir.resolve())] == 1
        assert metrics["scanner_yields_by_path"][str(huge_gen_dir.resolve())] == 32
        assert metrics["open_count"] == metrics["close_count"]


def test_resumable_scanners_close_all_iterators_on_exception_and_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from studyreg.storage import StoragePathError
    from studyreg.storage import scanning as scanning_mod

    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    job_id = uuid.uuid4()
    sub = jobs_root / str(job_id) / "ocr_scratch"
    sub.mkdir(parents=True, exist_ok=True)
    for i in range(15):
        (sub / f"f_{i:02d}.tmp").write_bytes(b"1")

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()

    # 1. Context-manager shutdown mid-subtree closes every open directory iterator cleanly.
    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as rec_ctx:
        rep = rec_ctx.run_once(
            dry_run=False,
            grace_seconds=0,
            batch_size=5,
            entry_budget=5,
            now_epoch=time.time() + 100,
        )
        assert rep.scratch_examined == 5
        assert rec_ctx._scratch_cursor._active_subtree is not None  # noqa: SLF001
        assert metrics["open_count"] > metrics["close_count"]

    assert metrics["open_count"] == metrics["close_count"]

    # 2. Exception mid-subtree traversal closes BOTH active subtree and outer directory handles.
    rec_err = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    rec_err.run_once(
        dry_run=False,
        grace_seconds=0,
        batch_size=5,
        entry_budget=5,
        now_epoch=time.time() + 100,
    )
    monkeypatch.setattr(
        scanning_mod,
        "_reject_symlink_component",
        MagicMock(side_effect=StoragePathError("Injected symlink error")),
    )
    with pytest.raises(StoragePathError, match="Injected symlink error"):
        rec_err.run_once(
            dry_run=False,
            grace_seconds=0,
            batch_size=5,
            entry_budget=5,
            now_epoch=time.time() + 100,
        )
    assert rec_err._scratch_cursor._active_subtree is None  # noqa: SLF001
    assert rec_err._scratch_cursor._iterator is None  # noqa: SLF001
    assert metrics["open_count"] == metrics["close_count"]


def test_thousands_of_empty_scratch_dirs_respect_directory_open_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test A: >=2,000 empty child dirs under scratch candidate obey directory_open_budget=10."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)

    huge_job_id = uuid.uuid4()
    old_mtime = time.time() - 7200
    huge_dir = jobs_root / str(huge_job_id)
    huge_dir.mkdir(parents=True)
    num_empty_dirs = 2_100
    empty_dirs: list[Path] = []
    for idx in range(num_empty_dirs):
        sub = huge_dir / f"empty_{idx:04d}"
        sub.mkdir()
        os.utime(sub, (old_mtime, old_mtime))
        empty_dirs.append(sub)
    os.utime(huge_dir, (old_mtime, old_mtime))

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    jobs_prefix = str(jobs_root.resolve())

    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as reconciler:
        now_future = time.time() + 7200
        entry_budget = 250
        dir_open_budget = 10
        completed_ids: set[uuid.UUID] = set()
        max_pending = 0
        passes = 0

        for _ in range(250):
            passes += 1
            attempts_before = sum(
                v
                for k, v in metrics["scanner_open_attempts_by_path"].items()
                if k.startswith(jobs_prefix)
            )
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=10,
                now_epoch=now_future,
                entry_budget=entry_budget,
                directory_open_budget=dir_open_budget,
            )
            attempts_this_pass = (
                sum(
                    v
                    for k, v in metrics["scanner_open_attempts_by_path"].items()
                    if k.startswith(jobs_prefix)
                )
                - attempts_before
            )
            assert attempts_this_pass <= dir_open_budget
            assert rep.scratch_directories_opened <= dir_open_budget
            assert rep.scratch_examined <= entry_budget

            subtree = reconciler._scratch_cursor._active_subtree  # noqa: SLF001
            if subtree is not None:
                max_pending = max(max_pending, len(subtree.pending_dirs))

            completed_ids.update(rep.scratch_cleaned)
            if huge_job_id not in completed_ids:
                assert huge_dir.exists()
            if (
                reconciler._scratch_cursor._iterator is None  # noqa: SLF001
                and reconciler._scratch_cursor._active_subtree is None  # noqa: SLF001
                and huge_job_id in completed_ids
            ):
                break

        assert passes >= 210
        assert max_pending >= 2_000
        assert completed_ids == {huge_job_id}
        assert not huge_dir.exists()
        assert metrics["scanner_opens_by_path"][str(huge_dir.resolve())] == 1
        assert metrics["scanner_yields_by_path"][str(huge_dir.resolve())] == num_empty_dirs
        for sub in empty_dirs:
            assert metrics["scanner_opens_by_path"][str(sub.resolve())] == 1
        assert metrics["open_count"] == metrics["close_count"]


def test_thousands_of_empty_generation_dirs_respect_directory_open_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test B: >=2,000 empty child dirs under a preview generation obey budget=10."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    doc_id = uuid.uuid4()
    huge_gen_id = uuid.uuid4()
    gens_root = tmp_path / "data" / "pages" / str(doc_id) / "generations"
    huge_gen_dir = gens_root / str(huge_gen_id)
    huge_gen_dir.mkdir(parents=True)
    num_empty_dirs = 2_050
    empty_dirs: list[Path] = []
    for idx in range(num_empty_dirs):
        sub = huge_gen_dir / f"nested_empty_{idx:04d}"
        sub.mkdir()
        empty_dirs.append(sub)

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()
    pages_prefix = str((tmp_path / "data" / "pages").resolve())

    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as reconciler:
        now_future = time.time() + 7200
        entry_budget = 250
        dir_open_budget = 10
        cleaned_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
        passes = 0

        for _ in range(250):
            passes += 1
            attempts_before = sum(
                v
                for k, v in metrics["scanner_open_attempts_by_path"].items()
                if k.startswith(pages_prefix)
            )
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=10,
                now_epoch=now_future,
                entry_budget=entry_budget,
                directory_open_budget=dir_open_budget,
            )
            attempts_this_pass = (
                sum(
                    v
                    for k, v in metrics["scanner_open_attempts_by_path"].items()
                    if k.startswith(pages_prefix)
                )
                - attempts_before
            )
            assert attempts_this_pass <= dir_open_budget
            assert rep.generations_directories_opened <= dir_open_budget
            assert rep.generations_examined <= entry_budget

            cleaned_pairs.update(rep.generations_cleaned)
            if (doc_id, huge_gen_id) not in cleaned_pairs:
                assert huge_gen_dir.exists()
            if (
                reconciler._gen_cursor._doc_iter is None  # noqa: SLF001
                and reconciler._gen_cursor._active_subtree is None  # noqa: SLF001
                and (doc_id, huge_gen_id) in cleaned_pairs
            ):
                break

        assert passes >= 205
        assert cleaned_pairs == {(doc_id, huge_gen_id)}
        assert not huge_gen_dir.exists()
        assert metrics["scanner_opens_by_path"][str(huge_gen_dir.resolve())] == 1
        assert metrics["scanner_yields_by_path"][str(huge_gen_dir.resolve())] == num_empty_dirs
        for sub in empty_dirs:
            assert metrics["scanner_opens_by_path"][str(sub.resolve())] == 1
        assert metrics["open_count"] == metrics["close_count"]


def test_vanished_queued_directory_consumes_open_budget_without_incrementing_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test C: vanished queued dir costs 1 directory-open unit, 0 entries, continues safely."""
    from studyreg.storage.scanning import ResumableDirCursor, scan_uuid_subdir_batch

    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    job_id = uuid.uuid4()
    job_dir = jobs_root / str(job_id)
    job_dir.mkdir(parents=True)
    for i in range(6):
        (job_dir / f"sub_{i:02d}").mkdir()

    metrics = _install_scandir_instrument(monkeypatch)
    cursor = ResumableDirCursor()
    try:
        # Pass 1: open jobs_root (1), job_dir (1), pop/open first child (1) => budget=3.
        # Remaining 5 queued dirs stay in pending_dirs.
        r1 = scan_uuid_subdir_batch(
            jobs_root,
            cursor=cursor,
            limit=5,
            entry_budget=20,
            directory_open_budget=3,
            error_context="job scratch",
        )
        assert r1.entries == ()
        assert r1.directories_opened == 3
        assert cursor._active_subtree is not None  # noqa: SLF001
        assert len(cursor._active_subtree.pending_dirs) == 5  # noqa: SLF001

        # Remove top queued dir so next pop encounters FileNotFoundError.
        vanished_dir = cursor._active_subtree.pending_dirs[-1]  # noqa: SLF001
        later_dirs = list(cursor._active_subtree.pending_dirs[:-1])  # noqa: SLF001
        vanished_dir.rmdir()

        # Pass 2: budget=1 tries vanished_dir => consumes 1 open unit, 0 entries_examined!
        attempts_before = sum(metrics["scanner_open_attempts_by_path"].values())
        r2 = scan_uuid_subdir_batch(
            jobs_root,
            cursor=cursor,
            limit=5,
            entry_budget=20,
            directory_open_budget=1,
            error_context="job scratch",
        )
        attempts_pass2 = sum(metrics["scanner_open_attempts_by_path"].values()) - attempts_before
        assert attempts_pass2 == 1
        assert r2.directories_opened == 1
        assert r2.entries_examined == 0
        assert r2.entries == ()
        assert cursor._active_subtree is not None  # noqa: SLF001
        assert len(cursor._active_subtree.pending_dirs) == 4  # noqa: SLF001

        # Pass 3+: later queued dirs are still processed and candidate eventually completes.
        completed_entries: list[tuple[uuid.UUID, float, bool]] = []
        for _ in range(10):
            rk = scan_uuid_subdir_batch(
                jobs_root,
                cursor=cursor,
                limit=5,
                entry_budget=20,
                directory_open_budget=2,
                error_context="job scratch",
            )
            assert rk.directories_opened <= 2
            completed_entries.extend(rk.entries)
            if rk.reached_end:
                break

        assert len(completed_entries) == 1
        assert completed_entries[0][0] == job_id
        assert completed_entries[0][2] is True
        for ld in later_dirs:
            assert metrics["scanner_opens_by_path"][str(ld.resolve())] == 1
        assert metrics["open_count"] == metrics["close_count"]
    finally:
        cursor.close()


def test_sibling_candidate_discovered_after_large_empty_candidate_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test D: sibling candidate after large empty-dir candidate is eventually discovered."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)

    huge_job_id = uuid.uuid4()
    sibling_job_id = uuid.uuid4()
    old_mtime = time.time() - 7200

    huge_dir = jobs_root / str(huge_job_id)
    huge_dir.mkdir(parents=True)
    for idx in range(2_000):
        sub = huge_dir / f"empty_{idx:04d}"
        sub.mkdir()
        os.utime(sub, (old_mtime, old_mtime))
    os.utime(huge_dir, (old_mtime, old_mtime))

    sib_dir = jobs_root / str(sibling_job_id)
    sib_dir.mkdir(parents=True)
    os.utime(sib_dir, (old_mtime, old_mtime))

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()

    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as reconciler:
        now_future = time.time() + 7200
        cleaned: set[uuid.UUID] = set()
        for _ in range(250):
            rep = reconciler.run_once(
                dry_run=False,
                grace_seconds=60,
                batch_size=10,
                now_epoch=now_future,
                entry_budget=250,
                directory_open_budget=10,
            )
            cleaned.update(rep.scratch_cleaned)
            if (
                reconciler._scratch_cursor._iterator is None  # noqa: SLF001
                and reconciler._scratch_cursor._active_subtree is None  # noqa: SLF001
                and {huge_job_id, sibling_job_id}.issubset(cleaned)
            ):
                break

        assert cleaned == {huge_job_id, sibling_job_id}
        assert not huge_dir.exists()
        assert not sib_dir.exists()
        assert metrics["open_count"] == metrics["close_count"]


def test_directory_open_budget_validation_and_error_shutdown_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test E: validate budget bounds and verify iterator cleanup on completion/errors/shutdown."""
    from studyreg.storage import StorageIOError, StoragePathError
    from studyreg.storage import scanning as scanning_mod
    from studyreg.storage.scanning import ResumableDirCursor, scan_uuid_subdir_batch

    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    job_id = uuid.uuid4()
    job_dir = jobs_root / str(job_id)
    for i in range(10):
        (job_dir / f"empty_{i:02d}").mkdir(parents=True, exist_ok=True)

    for bad_budget in (0, -1, True):
        cursor = ResumableDirCursor()
        with pytest.raises(ValueError, match="directory_open_budget must be a positive integer"):
            scan_uuid_subdir_batch(
                jobs_root,
                cursor=cursor,
                limit=5,
                directory_open_budget=bad_budget,
                error_context="job scratch",
            )
        cursor.close()

    metrics = _install_scandir_instrument(monkeypatch)
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = MagicMock()

    # 1. Shutdown mid-pending_dirs clears state and closes outer iterator cleanly.
    with ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    ) as rec_shutdown:
        rep = rec_shutdown.run_once(
            dry_run=False,
            grace_seconds=60,
            batch_size=5,
            entry_budget=20,
            directory_open_budget=3,
            now_epoch=time.time() + 7200,
        )
        assert rep.scratch_directories_opened <= 3
        assert rec_shutdown._scratch_cursor._active_subtree is not None  # noqa: SLF001
        assert metrics["open_count"] > metrics["close_count"]
    assert metrics["open_count"] == metrics["close_count"]

    # 2. StorageIOError on queued dir open closes ALL iterators cleanly.
    rec_io_err = ReconciliationService(
        session_factory=session_factory,
        storage=storage,
        job_repo=MagicMock(get_by_id=MagicMock(return_value=None)),
        doc_repo=MagicMock(
            get_by_id=MagicMock(return_value=None),
            list_committed_documents=MagicMock(return_value=[]),
        ),
        intent_repo=MagicMock(
            list_expired_leases=MagicMock(return_value=[]),
            get_by_id=MagicMock(return_value=None),
        ),
        lease_service=MagicMock(list_expired_jobs=MagicMock(return_value=[])),
    )
    rec_io_err.run_once(
        dry_run=False,
        grace_seconds=60,
        batch_size=5,
        entry_budget=20,
        directory_open_budget=3,
        now_epoch=time.time() + 7200,
    )
    real_scandir = scanning_mod.os.scandir

    def _failing_scandir(path: Path | str = ".") -> Any:
        if Path(path).name.startswith("empty_"):
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(scanning_mod.os, "scandir", _failing_scandir)
    with pytest.raises(StorageIOError):
        rec_io_err.run_once(
            dry_run=False,
            grace_seconds=60,
            batch_size=5,
            entry_budget=20,
            directory_open_budget=3,
            now_epoch=time.time() + 7200,
        )
    assert rec_io_err._scratch_cursor._active_subtree is None  # noqa: SLF001
    assert rec_io_err._scratch_cursor._iterator is None  # noqa: SLF001
    assert metrics["open_count"] == metrics["close_count"]

    # 3. Symlink rejection on queued dir also closes all iterators cleanly.
    monkeypatch.setattr(scanning_mod.os, "scandir", real_scandir)
    rec_io_err.reset_cursors()
    rec_io_err.run_once(
        dry_run=False,
        grace_seconds=60,
        batch_size=5,
        entry_budget=20,
        directory_open_budget=3,
        now_epoch=time.time() + 7200,
    )
    monkeypatch.setattr(
        scanning_mod,
        "_reject_symlink_component",
        MagicMock(side_effect=StoragePathError("queued symlink rejected")),
    )
    with pytest.raises(StoragePathError, match="queued symlink rejected"):
        rec_io_err.run_once(
            dry_run=False,
            grace_seconds=60,
            batch_size=5,
            entry_budget=20,
            directory_open_budget=3,
            now_epoch=time.time() + 7200,
        )
    assert rec_io_err._scratch_cursor._active_subtree is None  # noqa: SLF001
    assert rec_io_err._scratch_cursor._iterator is None  # noqa: SLF001
    assert metrics["open_count"] == metrics["close_count"]
