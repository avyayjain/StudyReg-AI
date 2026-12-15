"""Unit tests for UploadOrchestrationService boundaries, recovery, and invariants."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from studyreg.models import (
    DocumentType,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    IngestionJobStatus,
    ProcessingStatus,
    RegulationVersion,
    SourceDocument,
    UploadIntent,
    UploadIntentStatus,
)
from studyreg.services import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    IngestionEventAuditService,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    TransactionAResult,
    UploadOrchestrationError,
    UploadOrchestrationService,
    normalize_original_filename,
)
from studyreg.storage import (
    DEFAULT_MAX_UPLOAD_BYTES,
    ChecksumMismatchError,
    InvalidUploadError,
    PermanentVerificationResult,
    PromotionResult,
    PromotionStatus,
    StagedUploadMetadata,
    StagingWriteResult,
    StorageIOError,
    UploadSizeLimitError,
)

pytestmark = pytest.mark.unit


class _FakeStagingSession:
    def __init__(
        self,
        *,
        upload_id: uuid.UUID,
        max_bytes: int,
        fail_on_cleanup: bool = False,
        fail_on_close: bool = False,
    ) -> None:
        self._upload_id = upload_id
        self._max_bytes = max_bytes
        self.chunks_written: list[bytes] = []
        self.total_bytes = 0
        self.hasher = hashlib.sha256()
        self.finalized = False
        self.closed = False
        self.cleaned = False
        self.payload_exists = True
        self.fail_on_cleanup = fail_on_cleanup
        self.fail_on_close = fail_on_close
        self.lock_released = False
        self.events: list[str] = []

    @property
    def upload_id(self) -> uuid.UUID:
        return self._upload_id

    @property
    def metadata(self) -> StagedUploadMetadata:
        prefix = b"".join(self.chunks_written[:2])[:5]
        return StagedUploadMetadata(
            upload_id=self._upload_id,
            size_bytes=self.total_bytes,
            sha256=self.hasher.hexdigest(),
            finalized=self.finalized,
            has_pdf_header=prefix == b"%PDF-",
            payload_exists=self.payload_exists,
        )

    def write_chunk(self, data: bytes) -> StagingWriteResult:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise InvalidUploadError("Uploaded chunk must be bytes-like.")
        chunk = bytes(data)
        if not chunk:
            return StagingWriteResult(self._upload_id, 0, self.total_bytes)
        if self.total_bytes + len(chunk) > self._max_bytes:
            self.cleanup_payload()
            raise UploadSizeLimitError("Upload exceeds maximum size.")
        self.chunks_written.append(chunk)
        self.total_bytes += len(chunk)
        self.hasher.update(chunk)
        self.events.append("write_chunk")
        return StagingWriteResult(self._upload_id, len(chunk), self.total_bytes)

    def finalize(self, *, require_pdf_header: bool = True) -> StagedUploadMetadata:
        prefix = b"".join(self.chunks_written)[:5]
        if self.total_bytes == 0 or (require_pdf_header and prefix != b"%PDF-"):
            self.cleanup_payload()
            raise InvalidUploadError("Invalid PDF header.")
        self.finalized = True
        self.events.append("finalize")
        return self.metadata

    def cleanup_payload(self) -> bool:
        self.events.append("cleanup_payload")
        if self.fail_on_cleanup:
            raise OSError("Simulated cleanup failure")
        was = self.payload_exists
        self.payload_exists = False
        self.cleaned = True
        return was

    def close(self) -> None:
        self.events.append("close")
        self.closed = True
        self.lock_released = True
        if self.fail_on_close:
            raise OSError("Simulated close failure")

    def __enter__(self) -> _FakeStagingSession:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if exc_type is not None:
            self.cleanup_payload()
        self.close()


class _FakeStorage:
    def __init__(
        self,
        *,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        promotion_status: PromotionStatus = PromotionStatus.PROMOTED,
        promotion_created: bool = True,
        fail_promote_exc: Exception | None = None,
        verify_exists: bool = True,
        verify_matches: bool = True,
        fail_on_cleanup: bool = False,
        fail_on_close: bool = False,
        on_fs_call: Any = None,
    ) -> None:
        self.max_upload_bytes = max_upload_bytes
        self.promotion_status = promotion_status
        self.promotion_created = promotion_created
        self.fail_promote_exc = fail_promote_exc
        self.verify_exists = verify_exists
        self.verify_matches = verify_matches
        self.fail_on_cleanup = fail_on_cleanup
        self.fail_on_close = fail_on_close
        self.on_fs_call = on_fs_call
        self.sessions: list[_FakeStagingSession] = []
        self.promoted_calls: list[dict[str, Any]] = []
        self.verify_calls: list[dict[str, Any]] = []
        self.permanent_deleted = False

    def create_staging_session(
        self,
        upload_id: uuid.UUID | None = None,
        *,
        max_bytes: int | None = None,
    ) -> _FakeStagingSession:
        if self.on_fs_call:
            self.on_fs_call("create_staging_session")
        uid = upload_id or uuid.uuid4()
        sess = _FakeStagingSession(
            upload_id=uid,
            max_bytes=max_bytes or self.max_upload_bytes,
            fail_on_cleanup=self.fail_on_cleanup,
            fail_on_close=self.fail_on_close,
        )
        self.sessions.append(sess)
        return sess

    def write_staging_chunk(self, session: _FakeStagingSession, data: bytes) -> StagingWriteResult:
        if self.on_fs_call:
            self.on_fs_call("write_staging_chunk")
        return session.write_chunk(data)

    def finalize_staging_session(
        self,
        session: _FakeStagingSession,
        *,
        require_pdf_header: bool = True,
    ) -> StagedUploadMetadata:
        if self.on_fs_call:
            self.on_fs_call("finalize_staging_session")
        return session.finalize(require_pdf_header=require_pdf_header)

    def read_staged_metadata(self, target: Any) -> StagedUploadMetadata:
        return target.metadata

    def promote_staged_upload(
        self,
        session: _FakeStagingSession,
        *,
        storage_key: str,
        expected_sha256: str | None = None,
        cleanup_staged_payload: bool = True,
    ) -> PromotionResult:
        if self.on_fs_call:
            self.on_fs_call("promote_staged_upload")
        self.promoted_calls.append(
            {
                "upload_id": session.upload_id,
                "storage_key": storage_key,
                "expected_sha256": expected_sha256,
                "cleanup_staged_payload": cleanup_staged_payload,
            }
        )
        if self.fail_promote_exc is not None:
            raise self.fail_promote_exc
        meta = session.metadata
        if cleanup_staged_payload:
            session.cleanup_payload()
        return PromotionResult(
            upload_id=meta.upload_id,
            storage_key=storage_key,
            status=self.promotion_status,
            created=self.promotion_created,
            sha256=meta.sha256,
            existing_sha256=None if self.promotion_created else meta.sha256,
            size_bytes=meta.size_bytes,
        )

    def verify_permanent_file(
        self,
        storage_key: str,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        if self.on_fs_call:
            self.on_fs_call("verify_permanent_file")
        self.verify_calls.append({"storage_key": storage_key, "expected_sha256": expected_sha256})
        actual = expected_sha256 if self.verify_matches else "f" * 64
        return PermanentVerificationResult(
            storage_key=storage_key,
            exists=self.verify_exists,
            expected_sha256=expected_sha256,
            actual_sha256=actual if self.verify_exists else None,
            checksum_matches=self.verify_exists and self.verify_matches,
            size_bytes=12 if self.verify_exists else None,
        )

    def cleanup_staged_payload(self, upload_id: uuid.UUID) -> bool:
        return True

    def permanent_file_exists(self, storage_key: str) -> bool:
        return True


class _FakeSession:
    def __init__(self, *, fail_on_commit_call: int | None = None) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.fail_on_commit_call = fail_on_commit_call
        self.commit_calls = 0

    def commit(self) -> None:
        self.commit_calls += 1
        if self.fail_on_commit_call == self.commit_calls:
            raise OperationalError("COMMIT", {}, Exception("connection reset"))
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class _FakeSessionTracker:
    def __init__(self, *, fail_commit_on_session_index: int | None = None) -> None:
        self.active_sessions = 0
        self.created: list[_FakeSession] = []
        self.fail_commit_on_session_index = fail_commit_on_session_index

    def __call__(self) -> _FakeSession:
        idx = len(self.created) + 1
        fail_call = 1 if self.fail_commit_on_session_index == idx else None
        sess = _FakeSession(fail_on_commit_call=fail_call)
        self.active_sessions += 1
        orig_close = sess.close

        def _tracked_close() -> None:
            self.active_sessions -= 1
            orig_close()

        sess.close = _tracked_close  # type: ignore[method-assign]
        self.created.append(sess)
        return sess


class _FakeVersionRepo:
    def __init__(self, version: RegulationVersion | None) -> None:
        self.version = version

    def get_by_id(self, _s: Any, _vid: uuid.UUID) -> RegulationVersion | None:
        return self.version


class _FakeDocRepo:
    def __init__(
        self, existing: SourceDocument | None = None, by_id: SourceDocument | None = None
    ) -> None:
        self.existing = existing
        self.by_id = by_id

    def get_by_version_and_checksum(
        self, _s: Any, _vid: uuid.UUID, _sha: str
    ) -> SourceDocument | None:
        return self.existing

    def get_by_id(self, _s: Any, _did: uuid.UUID) -> SourceDocument | None:
        return self.by_id


class _FakeJobRepo:
    def __init__(self, jobs: list[IngestionJob] | None = None) -> None:
        self.jobs = jobs or []

    def list_for_document(self, _s: Any, _did: uuid.UUID) -> list[IngestionJob]:
        return self.jobs


class _FakeIntentRepo:
    def __init__(self) -> None:
        self.intents: dict[uuid.UUID, UploadIntent] = {}

    def get_by_id(self, _s: Any, uid: uuid.UUID, **_kw: Any) -> UploadIntent | None:
        return self.intents.get(uid)


class _FakeIntentService:
    def __init__(
        self,
        intent_repo: _FakeIntentRepo,
        *,
        fail_create_exc: Exception | None = None,
        fail_cleanup_exc: Exception | None = None,
        fail_mark_failed_exc: Exception | None = None,
        reconcile_exc: Exception | None = None,
    ) -> None:
        self.intent_repo = intent_repo
        self.fail_create_exc = fail_create_exc
        self.fail_cleanup_exc = fail_cleanup_exc
        self.fail_mark_failed_exc = fail_mark_failed_exc
        self.reconcile_exc = reconcile_exc
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def create_promoting_intent(self, _s: Any, **kw: Any) -> UploadIntent:
        self.calls.append(("create_promoting_intent", kw))
        if self.fail_create_exc is not None:
            raise self.fail_create_exc
        intent = UploadIntent(
            id=kw["upload_id"],
            regulation_version_id=kw["regulation_version_id"],
            source_document_id=kw["source_document_id"],
            target_storage_key=kw["target_storage_key"],
            expected_sha256=kw["expected_sha256"],
            status=UploadIntentStatus.PROMOTING,
            worker_id=kw["worker_id"],
            lease_expires_at=kw["lease_expires_at"],
        )
        self.intent_repo.intents[intent.id] = intent
        return intent

    def mark_failed(self, _s: Any, **kw: Any) -> UploadIntent:
        self.calls.append(("mark_failed", kw))
        if self.fail_mark_failed_exc is not None:
            raise self.fail_mark_failed_exc
        intent = self.intent_repo.intents[kw["upload_id"]]
        intent.status = UploadIntentStatus.FAILED.value
        intent.worker_id = None
        intent.lease_expires_at = None
        return intent

    def transition_to_cleanup_pending(self, _s: Any, **kw: Any) -> UploadIntent:
        self.calls.append(("transition_to_cleanup_pending", kw))
        if self.fail_cleanup_exc is not None:
            raise self.fail_cleanup_exc
        intent = self.intent_repo.intents[kw["upload_id"]]
        intent.status = UploadIntentStatus.CLEANUP_PENDING.value
        intent.worker_id = kw["worker_id"]
        intent.lease_expires_at = kw["lease_expires_at"]
        return intent

    def reconcile_registered_from_existing_document(self, _s: Any, **kw: Any) -> UploadIntent:
        self.calls.append(("reconcile_registered_from_existing_document", kw))
        if self.reconcile_exc is not None:
            raise self.reconcile_exc
        intent = self.intent_repo.intents[kw["upload_id"]]
        intent.status = UploadIntentStatus.REGISTERED.value
        intent.worker_id = None
        intent.lease_expires_at = None
        return intent


class _FakeRegistrationService:
    def __init__(
        self,
        intent_repo: _FakeIntentRepo,
        doc_repo: _FakeDocRepo,
        job_repo: _FakeJobRepo,
        *,
        fail_exc: Exception | None = None,
    ) -> None:
        self.intent_repo = intent_repo
        self.doc_repo = doc_repo
        self.job_repo = job_repo
        self.fail_exc = fail_exc
        self.calls = 0

    def register_uploaded_document(self, _s: Any, **kw: Any) -> TransactionAResult:
        self.calls += 1
        if self.fail_exc is not None:
            raise self.fail_exc
        intent = self.intent_repo.intents[kw["upload_id"]]
        intent.status = UploadIntentStatus.REGISTERED.value
        intent.worker_id = None
        intent.lease_expires_at = None
        doc = SourceDocument(
            id=intent.source_document_id,
            regulation_version_id=kw["regulation_version_id"],
            language=kw["language"],
            document_type=kw["document_type"],
            original_filename=kw["original_filename"],
            storage_key=kw["storage_key"],
            sha256_checksum=kw["sha256_checksum"],
            processing_status=ProcessingStatus.PENDING,
        )
        self.doc_repo.by_id = doc
        job = IngestionJob(
            id=uuid.uuid4(),
            source_document_id=doc.id,
            attempt_number=1,
            status=IngestionJobStatus.PENDING,
        )
        self.job_repo.jobs = [job]
        evt = IngestionEvent(
            id=uuid.uuid4(),
            ingestion_job_id=job.id,
            event_type=IngestionEventType.FILE_VALIDATION,
            event_status=IngestionEventStatus.SUCCEEDED,
        )
        return TransactionAResult(intent, doc, job, evt)


def _sample_version() -> RegulationVersion:
    from datetime import date

    return RegulationVersion(
        id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        version_label="2026",
        valid_from=date(2026, 1, 1),
    )


def test_happy_path_streaming_no_open_db_during_fs_and_filename_isolated() -> None:
    """Happy path streams incrementally, keeps DB closed for FS I/O, ignores filename."""
    version = _sample_version()
    tracker = _FakeSessionTracker()
    fs_db_counts: list[tuple[str, int]] = []

    storage = _FakeStorage(
        on_fs_call=lambda op: fs_db_counts.append((op, tracker.active_sessions)),
    )
    intent_repo = _FakeIntentRepo()
    doc_repo = _FakeDocRepo()
    job_repo = _FakeJobRepo()
    intent_svc = _FakeIntentService(intent_repo)
    reg_svc = _FakeRegistrationService(intent_repo, doc_repo, job_repo)

    svc = UploadOrchestrationService(
        storage=storage,
        session_factory=tracker,
        intent_service=intent_svc,  # type: ignore[arg-type]
        registration_service=reg_svc,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=doc_repo,  # type: ignore[arg-type]
        job_repo=job_repo,  # type: ignore[arg-type]
        intent_repo=intent_repo,  # type: ignore[arg-type]
    )

    chunks_list = [b"%PDF-1.7\n", b"Part A ", b"", b"Part B %%EOF"]

    def _chunk_gen() -> Iterable[bytes]:
        yield from chunks_list

    res = svc.upload_and_register(
        regulation_version_id=version.id,
        language="de",
        document_type=DocumentType.ORIGINAL,
        original_filename=r"C:\Users\student\Desktop\..\..\secret.pdf",
        chunks=_chunk_gen(),
    )

    # DB was NEVER open during any filesystem call (staging, streaming, finalize, promote, verify).
    assert fs_db_counts and all(active == 0 for _, active in fs_db_counts)

    # Same UUID used for UploadIntent.id and reserved SourceDocument.id; client filename ignored.
    assert res.upload_id == res.source_document_id
    assert res.storage_key == f"documents/{version.id}/{res.source_document_id}.pdf"
    assert "secret.pdf" not in res.storage_key
    assert doc_repo.by_id is not None and doc_repo.by_id.original_filename == "secret.pdf"
    assert res.sha256_checksum == hashlib.sha256(b"".join(chunks_list)).hexdigest()
    assert res.promotion_status == PromotionStatus.PROMOTED
    assert res.reconciled is False

    # Unique per-upload worker_id was assigned; staging session cleaned and lock released.
    create_kw = intent_svc.calls[0][1]
    assert create_kw["worker_id"] == f"upload-{res.upload_id}"
    assert create_kw["lease_expires_at"] > datetime.now(UTC)
    assert storage.sessions[0].cleaned is True
    assert storage.sessions[0].lock_released is True
    assert len(tracker.created) == 2
    assert all(s.committed and s.closed for s in tracker.created)


def test_normalize_original_filename_rules() -> None:
    """Client filenames strip directories, reject control chars/traversal, and bound length."""
    assert normalize_original_filename(r"C:\tmp\PO_2026.pdf") == "PO_2026.pdf"
    assert normalize_original_filename("/var/uploads/PO 2026.pdf") == "PO 2026.pdf"
    for bad in ("", "   ", ".", "..", "dir/", "bad\x00name.pdf", "x" * 256):
        with pytest.raises(RegistrationIntegrityError):
            normalize_original_filename(bad)


def test_pre_intent_validation_failures_abort_before_durable_intent() -> None:
    """Invalid chunks, size limit, and non-PDF headers fail before any DB intent transaction."""
    version = _sample_version()
    tracker = _FakeSessionTracker()
    storage = _FakeStorage(max_upload_bytes=16)
    intent_repo = _FakeIntentRepo()
    intent_svc = _FakeIntentService(intent_repo)
    svc = UploadOrchestrationService(
        storage=storage,
        session_factory=tracker,
        intent_service=intent_svc,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo,  # type: ignore[arg-type]
    )

    # Single bytes/str instead of iterable rejected before staging.
    with pytest.raises(InvalidUploadError):
        svc.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="po.pdf",
            chunks=b"%PDF-1.7\n",  # type: ignore[arg-type]
        )
    assert len(tracker.created) == 0

    # Caller max_bytes cannot exceed storage max_upload_bytes.
    with pytest.raises(UploadSizeLimitError):
        svc.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="po.pdf",
            chunks=[b"%PDF-1.7\n"],
            max_bytes=17,
        )

    # Non-bytes item inside iterable cleans up staging and skips DB.
    with pytest.raises(InvalidUploadError):
        svc.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="po.pdf",
            chunks=["not-bytes"],  # type: ignore[list-item]
        )
    assert storage.sessions[-1].cleaned and storage.sessions[-1].lock_released
    assert len(tracker.created) == 0

    # Oversized upload fails during streaming without creating intent.
    with pytest.raises(UploadSizeLimitError):
        svc.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="po.pdf",
            chunks=[b"%PDF-1.7\n1234567", b"excess"],
        )
    assert storage.sessions[-1].cleaned and storage.sessions[-1].lock_released
    assert len(tracker.created) == 0

    # Invalid PDF header fails finalize without creating intent.
    with pytest.raises(InvalidUploadError):
        svc.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="po.pdf",
            chunks=[b"<html>bad</html>"],
        )
    assert storage.sessions[-1].cleaned and storage.sessions[-1].lock_released
    assert len(tracker.created) == 0


def test_duplicate_precheck_and_intent_commit_failure_prevent_promotion() -> None:
    """Duplicate pre-check or durable intent commit failure blocks promotion and cleans .tmp."""
    version = _sample_version()
    existing_doc = SourceDocument(
        id=uuid.uuid4(),
        regulation_version_id=version.id,
        language="de",
        document_type=DocumentType.ORIGINAL,
        original_filename="existing.pdf",
        storage_key="documents/v/existing.pdf",
        sha256_checksum="a" * 64,
    )

    # 1. Duplicate pre-check stops before intent creation or promotion.
    tracker1 = _FakeSessionTracker()
    storage1 = _FakeStorage()
    intent_repo1 = _FakeIntentRepo()
    intent_svc1 = _FakeIntentService(intent_repo1)
    svc1 = UploadOrchestrationService(
        storage=storage1,
        session_factory=tracker1,
        intent_service=intent_svc1,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(existing=existing_doc),  # type: ignore[arg-type]
        intent_repo=intent_repo1,  # type: ignore[arg-type]
    )
    with pytest.raises(DuplicateRegistrationError):
        svc1.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="dup.pdf",
            chunks=[b"%PDF-1.7\ndup"],
        )
    assert intent_svc1.calls == []
    assert storage1.promoted_calls == []
    assert storage1.sessions[0].cleaned and storage1.sessions[0].lock_released

    # 2. Intent commit SQL failure prevents promotion cleanly.
    tracker2 = _FakeSessionTracker(fail_commit_on_session_index=1)
    storage2 = _FakeStorage()
    intent_repo2 = _FakeIntentRepo()
    intent_svc2 = _FakeIntentService(intent_repo2)
    svc2 = UploadOrchestrationService(
        storage=storage2,
        session_factory=tracker2,
        intent_service=intent_svc2,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo2,  # type: ignore[arg-type]
    )
    with pytest.raises(UploadOrchestrationError):
        svc2.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="db_down.pdf",
            chunks=[b"%PDF-1.7\nok"],
        )
    assert tracker2.created[0].rolled_back is True
    assert storage2.promoted_calls == []
    assert storage2.sessions[0].cleaned and storage2.sessions[0].lock_released


def test_promotion_and_verification_failures_never_run_transaction_a() -> None:
    """Promotion/checksum error blocks Transaction A and marks failed or cleanup_pending."""
    version = _sample_version()

    # 1. Promotion IO error before creating permanent file marks intent 'failed'.
    tracker1 = _FakeSessionTracker()
    storage1 = _FakeStorage(fail_promote_exc=StorageIOError("disk full"))
    intent_repo1 = _FakeIntentRepo()
    intent_svc1 = _FakeIntentService(intent_repo1)
    reg_svc1 = _FakeRegistrationService(intent_repo1, _FakeDocRepo(), _FakeJobRepo())
    svc1 = UploadOrchestrationService(
        storage=storage1,
        session_factory=tracker1,
        intent_service=intent_svc1,  # type: ignore[arg-type]
        registration_service=reg_svc1,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo1,  # type: ignore[arg-type]
    )
    with pytest.raises(StorageIOError):
        svc1.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="io.pdf",
            chunks=[b"%PDF-1.7\nbody"],
        )
    assert reg_svc1.calls == 0
    assert [name for name, _ in intent_svc1.calls] == ["create_promoting_intent", "mark_failed"]

    # 2. Permanent verification checksum mismatch never enters Transaction A -> cleanup_pending.
    tracker2 = _FakeSessionTracker()
    storage2 = _FakeStorage(verify_matches=False)
    intent_repo2 = _FakeIntentRepo()
    intent_svc2 = _FakeIntentService(intent_repo2)
    reg_svc2 = _FakeRegistrationService(intent_repo2, _FakeDocRepo(), _FakeJobRepo())
    svc2 = UploadOrchestrationService(
        storage=storage2,
        session_factory=tracker2,
        intent_service=intent_svc2,  # type: ignore[arg-type]
        registration_service=reg_svc2,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo2,  # type: ignore[arg-type]
    )
    with pytest.raises(ChecksumMismatchError):
        svc2.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="bad_perm.pdf",
            chunks=[b"%PDF-1.7\nbody"],
        )
    assert reg_svc2.calls == 0
    assert [name for name, _ in intent_svc2.calls] == [
        "create_promoting_intent",
        "transition_to_cleanup_pending",
    ]


def test_transaction_a_failure_lease_safety_and_cleanup_error_masking_prevention() -> None:
    """Tx A failures preserve permanent file, respect lease loss, and never mask primary errors."""
    version = _sample_version()

    # 1. Deterministic duplicate failure moves to cleanup_pending only with valid lease.
    tracker1 = _FakeSessionTracker()
    storage1 = _FakeStorage(fail_on_cleanup=True, fail_on_close=True)
    intent_repo1 = _FakeIntentRepo()
    intent_svc1 = _FakeIntentService(intent_repo1)
    reg_svc1 = _FakeRegistrationService(
        intent_repo1,
        _FakeDocRepo(),
        _FakeJobRepo(),
        fail_exc=DuplicateRegistrationError(
            "dup race", conflict_reason="duplicate_version_checksum"
        ),
    )
    svc1 = UploadOrchestrationService(
        storage=storage1,
        session_factory=tracker1,
        intent_service=intent_svc1,  # type: ignore[arg-type]
        registration_service=reg_svc1,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo1,  # type: ignore[arg-type]
    )
    with pytest.raises(DuplicateRegistrationError):
        svc1.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="race.pdf",
            chunks=[b"%PDF-1.7\nbody"],
        )
    assert storage1.permanent_deleted is False
    assert [name for name, _ in intent_svc1.calls] == [
        "create_promoting_intent",
        "transition_to_cleanup_pending",
    ]
    # Even when cleanup_payload & close raise, DuplicateRegistrationError propagates cleanly.
    assert storage1.sessions[0].lock_released is True

    # 2. Lost lease prevents unsafe transition_to_cleanup_pending call.
    tracker2 = _FakeSessionTracker()
    storage2 = _FakeStorage()
    intent_repo2 = _FakeIntentRepo()
    intent_svc2 = _FakeIntentService(intent_repo2)
    reg_svc2 = _FakeRegistrationService(
        intent_repo2,
        _FakeDocRepo(),
        _FakeJobRepo(),
        fail_exc=LeaseOwnershipError("lease expired"),
    )
    svc2 = UploadOrchestrationService(
        storage=storage2,
        session_factory=tracker2,
        intent_service=intent_svc2,  # type: ignore[arg-type]
        registration_service=reg_svc2,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=_FakeDocRepo(),  # type: ignore[arg-type]
        intent_repo=intent_repo2,  # type: ignore[arg-type]
    )
    with pytest.raises(LeaseOwnershipError):
        svc2.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="lost.pdf",
            chunks=[b"%PDF-1.7\nbody"],
        )
    assert [name for name, _ in intent_svc2.calls] == ["create_promoting_intent"]


def test_ambiguous_commit_reconciliation_success_and_preserved_recovery() -> None:
    """Ambiguous commit reconciles exact matching docs to success; unverified preserves state."""
    version = _sample_version()
    payload = b"%PDF-1.7\nreconcile body"
    sha = hashlib.sha256(payload).hexdigest()

    # 1. Ambiguous commit where matching SourceDocument exists -> reconciled as success.
    tracker_ok = _FakeSessionTracker(fail_commit_on_session_index=2)
    storage_ok = _FakeStorage()
    intent_repo_ok = _FakeIntentRepo()
    doc_repo_ok = _FakeDocRepo()
    job_repo_ok = _FakeJobRepo()
    intent_svc_ok = _FakeIntentService(intent_repo_ok)
    reg_svc_ok = _FakeRegistrationService(intent_repo_ok, doc_repo_ok, job_repo_ok)
    svc_ok = UploadOrchestrationService(
        storage=storage_ok,
        session_factory=tracker_ok,
        intent_service=intent_svc_ok,  # type: ignore[arg-type]
        registration_service=reg_svc_ok,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=doc_repo_ok,  # type: ignore[arg-type]
        job_repo=job_repo_ok,  # type: ignore[arg-type]
        intent_repo=intent_repo_ok,  # type: ignore[arg-type]
    )
    res = svc_ok.upload_and_register(
        regulation_version_id=version.id,
        language="de",
        document_type="original",
        original_filename="ambig_ok.pdf",
        chunks=[payload],
    )
    assert res.reconciled is True
    assert res.sha256_checksum == sha
    assert reg_svc_ok.calls == 1  # Never blindly retried Transaction A!
    assert any(
        name == "reconcile_registered_from_existing_document" for name, _ in intent_svc_ok.calls
    )
    assert storage_ok.sessions[0].cleaned and storage_ok.sessions[0].lock_released

    # 2. Ambiguous commit without safely verifiable doc preserves intent & file, raises error.
    tracker_fail = _FakeSessionTracker(fail_commit_on_session_index=2)
    storage_fail = _FakeStorage()
    intent_repo_fail = _FakeIntentRepo()
    doc_repo_fail = _FakeDocRepo()
    job_repo_fail = _FakeJobRepo()
    intent_svc_fail = _FakeIntentService(
        intent_repo_fail,
        reconcile_exc=RegistrationIntegrityError("missing document"),
    )
    reg_svc_fail = _FakeRegistrationService(intent_repo_fail, doc_repo_fail, job_repo_fail)
    svc_fail = UploadOrchestrationService(
        storage=storage_fail,
        session_factory=tracker_fail,
        intent_service=intent_svc_fail,  # type: ignore[arg-type]
        registration_service=reg_svc_fail,  # type: ignore[arg-type]
        version_repo=_FakeVersionRepo(version),  # type: ignore[arg-type]
        document_repo=doc_repo_fail,  # type: ignore[arg-type]
        job_repo=job_repo_fail,  # type: ignore[arg-type]
        intent_repo=intent_repo_fail,  # type: ignore[arg-type]
    )
    with pytest.raises(AmbiguousRegistrationError):
        svc_fail.upload_and_register(
            regulation_version_id=version.id,
            language="de",
            document_type="original",
            original_filename="ambig_fail.pdf",
            chunks=[payload],
        )
    assert reg_svc_fail.calls == 1
    # Never marked failed or deleted permanent file.
    assert not any(name == "mark_failed" for name, _ in intent_svc_fail.calls)
    assert storage_fail.permanent_deleted is False
    assert storage_fail.sessions[0].lock_released is True


def test_constructor_validates_lease_duration_and_audit_export_intact() -> None:
    """Service rejects invalid lease durations."""
    assert IngestionEventAuditService is not None
    with pytest.raises(ValueError, match="lease_duration"):
        UploadOrchestrationService(
            storage=_FakeStorage(),
            session_factory=_FakeSessionTracker(),
            lease_duration=timedelta(seconds=0),
        )
    with pytest.raises(ValueError, match="lease_duration"):
        UploadOrchestrationService(
            storage=_FakeStorage(),
            session_factory=_FakeSessionTracker(),
            lease_duration=timedelta(hours=25),
        )
