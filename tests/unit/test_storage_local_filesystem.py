"""Filesystem integration tests for LocalDocumentStorage staging, locking, and promotion."""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from pathlib import Path

import pytest

from studyreg.storage import (
    DEFAULT_MAX_UPLOAD_BYTES,
    DocumentStorage,
    InvalidUploadError,
    LocalDocumentStorage,
    PromotionStatus,
    UploadLockError,
    UploadSizeLimitError,
    UploadStagingSession,
)

pytestmark = pytest.mark.unit


def _make_storage(
    tmp_path: Path, *, max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
) -> LocalDocumentStorage:
    data_dir = tmp_path / "data"
    return LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=data_dir / "documents",
        temp_storage_dir=data_dir / "temp",
        max_upload_bytes=max_upload_bytes,
    )


def test_valid_staged_upload_streaming_and_sha256_correctness(tmp_path: Path) -> None:
    """Multi-chunk streaming writes accurate bytes, computes SHA-256, and exposes metadata."""
    storage = _make_storage(tmp_path)
    assert isinstance(storage, DocumentStorage)
    assert storage.max_upload_bytes == 50 * 1024 * 1024

    chunks = [b"%PDF-", b"1.7\n", b"Pr\xc3\xbcfungsordnung \xc2\xa7 15 ", b"Abs. 2\n%%EOF"]
    full_payload = b"".join(chunks)
    expected_sha256 = hashlib.sha256(full_payload).hexdigest()

    with storage.create_staging_session() as session:
        assert isinstance(session, UploadStagingSession)
        total = 0
        for chunk in chunks:
            write_res = storage.write_staging_chunk(session, chunk)
            total += len(chunk)
            assert write_res.bytes_written == len(chunk)
            assert write_res.total_bytes == total

        # Empty chunk is a safe no-op.
        noop = storage.write_staging_chunk(session, b"")
        assert noop.bytes_written == 0
        assert noop.total_bytes == len(full_payload)

        meta = storage.finalize_staging_session(session)
        assert meta.finalized is True
        assert meta.has_pdf_header is True
        assert meta.size_bytes == len(full_payload)
        assert meta.sha256 == expected_sha256
        assert meta.payload_exists is True

        disk_meta = storage.read_staged_metadata(session.upload_id)
        assert disk_meta == meta
        assert storage.read_staged_metadata(session) == meta

        # Sentinel .lock file remains preserved as a zero-byte sentinel while active/after release.
        lock_file = tmp_path / "data" / "temp" / "uploads" / f"{session.upload_id}.lock"
        assert lock_file.exists()

    # Writing after session close is rejected cleanly.
    with pytest.raises(InvalidUploadError):
        storage.write_staging_chunk(session, b"more")


def test_streaming_size_limit_enforcement_and_boundary(tmp_path: Path) -> None:
    """Exact max_bytes succeeds; max_bytes + 1 raises UploadSizeLimitError and cleans payload."""
    storage = _make_storage(tmp_path, max_upload_bytes=16)

    exact_payload = b"%PDF-1.7\n1234567"
    assert len(exact_payload) == 16
    with storage.create_staging_session() as s_ok:
        storage.write_staging_chunk(s_ok, exact_payload[:8])
        storage.write_staging_chunk(s_ok, exact_payload[8:])
        meta = storage.finalize_staging_session(s_ok)
        assert meta.size_bytes == 16

    with storage.create_staging_session() as s_over:
        upload_id = s_over.upload_id
        storage.write_staging_chunk(s_over, b"%PDF-1.7\n12345")
        with pytest.raises(UploadSizeLimitError, match="16 bytes"):
            storage.write_staging_chunk(s_over, b"678")

    tmp_file = tmp_path / "data" / "temp" / "uploads" / f"{upload_id}.tmp"
    assert not tmp_file.exists()


@pytest.mark.parametrize(
    "bad_payload",
    [
        b"",
        b"%PD",
        b"<html>not a pdf</html>",
        b"PK\x03\x04zip-archive",
    ],
)
def test_invalid_pdf_header_and_empty_payload_rejected(tmp_path: Path, bad_payload: bytes) -> None:
    """Invalid or empty PDF headers fail finalize() and purge temporary `.tmp` payloads."""
    storage = _make_storage(tmp_path)
    with storage.create_staging_session() as session:
        upload_id = session.upload_id
        if bad_payload:
            storage.write_staging_chunk(session, bad_payload)
        with pytest.raises(InvalidUploadError):
            storage.finalize_staging_session(session, require_pdf_header=True)

    assert not (tmp_path / "data" / "temp" / "uploads" / f"{upload_id}.tmp").exists()


def test_duplicate_upload_identifier_and_concurrent_locking(tmp_path: Path) -> None:
    """Only one session can own a given upload_id concurrently or while `.tmp` exists."""
    storage = _make_storage(tmp_path)
    shared_id = uuid.uuid4()

    # 1. While session 1 holds the lock, session 2 fails immediately.
    with storage.create_staging_session(upload_id=shared_id) as s1:
        storage.write_staging_chunk(s1, b"%PDF-1.7\nlocked")
        with pytest.raises(UploadLockError):
            storage.create_staging_session(upload_id=shared_id)
        storage.finalize_staging_session(s1)

    # 2. Even after s1 exits, uncleaned `.tmp` for shared_id prevents silent clobbering.
    with pytest.raises(UploadLockError, match="Duplicate"):
        storage.create_staging_session(upload_id=shared_id)

    # 3. Real multi-threaded race across fresh upload_id: exactly 1 winner, 1 UploadLockError.
    race_id = uuid.uuid4()
    barrier = threading.Barrier(2)
    winners: list[uuid.UUID] = []
    errors: list[Exception] = []
    lock_guard = threading.Lock()

    def _try_acquire() -> None:
        barrier.wait(timeout=5)
        try:
            with storage.create_staging_session(upload_id=race_id) as sess:
                with lock_guard:
                    winners.append(sess.upload_id)
                time.sleep(0.05)
        except UploadLockError as exc:
            with lock_guard:
                errors.append(exc)

    t1 = threading.Thread(target=_try_acquire)
    t2 = threading.Thread(target=_try_acquire)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert len(winners) == 1
    assert len(errors) == 1


def test_lock_released_and_payload_cleaned_after_exception(tmp_path: Path) -> None:
    """Unhandled exceptions inside staging context delete `.tmp` and release `.lock`."""
    storage = _make_storage(tmp_path)
    upload_id = uuid.uuid4()

    with pytest.raises(RuntimeError, match="stream aborted"):
        with storage.create_staging_session(upload_id=upload_id) as session:
            storage.write_staging_chunk(session, b"%PDF-1.7\npartial stream")
            raise RuntimeError("stream aborted")

    tmp_file = tmp_path / "data" / "temp" / "uploads" / f"{upload_id}.tmp"
    lock_file = tmp_path / "data" / "temp" / "uploads" / f"{upload_id}.lock"
    assert not tmp_file.exists()
    assert lock_file.exists()

    # Subsequent session can acquire the released lock cleanly.
    with storage.create_staging_session(upload_id=upload_id) as retry_session:
        storage.write_staging_chunk(retry_session, b"%PDF-1.7\nrecovered")
        meta = storage.finalize_staging_session(retry_session)
        assert meta.finalized is True


def test_permanent_promotion_duplicates_conflicts_and_safe_cleanup(tmp_path: Path) -> None:
    """Promotion verifies SHA-256, rejects overwrites, and returns duplicate/conflict statuses."""
    storage = _make_storage(tmp_path)
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    storage_key = f"documents/{ver_id}/{doc_id}.pdf"
    permanent_file = tmp_path / "data" / "documents" / storage_key

    pdf_v1 = b"%PDF-1.7\nOriginal regulation v1\n%%EOF"
    sha_v1 = hashlib.sha256(pdf_v1).hexdigest()

    # 1. Valid promotion.
    with storage.create_staging_session() as s1:
        upload_1 = s1.upload_id
        storage.write_staging_chunk(s1, pdf_v1)
        storage.finalize_staging_session(s1)
        res1 = storage.promote_staged_upload(
            s1,
            storage_key=storage_key,
            expected_sha256=sha_v1.upper(),
        )

    assert res1.status == PromotionStatus.PROMOTED
    assert res1.created is True
    assert res1.sha256 == sha_v1
    assert res1.existing_sha256 is None
    assert res1.size_bytes == len(pdf_v1)
    assert storage.permanent_file_exists(storage_key) is True
    assert permanent_file.read_bytes() == pdf_v1
    assert not (tmp_path / "data" / "temp" / "uploads" / f"{upload_1}.tmp").exists()

    verify_ok = storage.verify_permanent_file(storage_key, expected_sha256=sha_v1)
    assert verify_ok.exists is True
    assert verify_ok.checksum_matches is True
    assert verify_ok.actual_sha256 == sha_v1
    assert verify_ok.size_bytes == len(pdf_v1)

    # 2. Existing identical target returns DUPLICATE_IDENTICAL without overwriting.
    orig_stat = permanent_file.stat()
    with storage.create_staging_session() as s2:
        storage.write_staging_chunk(s2, pdf_v1)
        storage.finalize_staging_session(s2)
        res2 = storage.promote_staged_upload(s2, storage_key=storage_key)

    assert res2.status == PromotionStatus.DUPLICATE_IDENTICAL
    assert res2.created is False
    assert res2.sha256 == sha_v1
    assert res2.existing_sha256 == sha_v1
    assert permanent_file.read_bytes() == pdf_v1
    assert permanent_file.stat().st_ino == orig_stat.st_ino

    # 3. Existing target with DIFFERENT content returns conflict, preserving original.
    pdf_different = b"%PDF-1.7\nTampered or different PDF\n%%EOF"
    sha_different = hashlib.sha256(pdf_different).hexdigest()
    with storage.create_staging_session() as s3:
        storage.write_staging_chunk(s3, pdf_different)
        storage.finalize_staging_session(s3)
        res3 = storage.promote_staged_upload(s3, storage_key=storage_key)

    assert res3.status == PromotionStatus.CONFLICT_CHECKSUM_MISMATCH
    assert res3.created is False
    assert res3.sha256 == sha_different
    assert res3.existing_sha256 == sha_v1
    assert permanent_file.read_bytes() == pdf_v1
    assert (
        storage.verify_permanent_file(storage_key, expected_sha256=sha_different).checksum_matches
        is False
    )

    # 4. External cleanup removes uncontended `.tmp`, refuses active `.tmp`, keeps permanent PDF.
    with storage.create_staging_session() as active_sess:
        storage.write_staging_chunk(active_sess, pdf_v1)
        storage.finalize_staging_session(active_sess)
        with pytest.raises(UploadLockError):
            storage.cleanup_staged_payload(active_sess.upload_id)

    # Now active_sess lock is released, external cleanup deletes `.tmp` cleanly.
    assert storage.cleanup_staged_payload(active_sess.upload_id) is True
    assert storage.cleanup_staged_payload(active_sess.upload_id) is False
    assert (tmp_path / "data" / "temp" / "uploads" / f"{active_sess.upload_id}.lock").exists()
    assert permanent_file.read_bytes() == pdf_v1


def test_non_pdf_finalized_without_header_check_cannot_be_promoted(tmp_path: Path) -> None:
    """Promoting a non-PDF finalized with require_pdf_header=False fails and preserves .tmp."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    non_pdf = b"<html>not a PDF document</html>"
    target_key = f"documents/{uuid.uuid4()}/{uuid.uuid4()}.pdf"

    with storage.create_staging_session() as session:
        upload_id = session.upload_id
        storage.write_staging_chunk(session, non_pdf)
        meta = storage.finalize_staging_session(session, require_pdf_header=False)
        assert meta.finalized is True
        assert meta.has_pdf_header is False

        with pytest.raises(InvalidUploadError, match="%PDF-") as exc_info:
            storage.promote_staged_upload(session, storage_key=target_key)
        assert exc_info.value.error_code == "INVALID_PDF_HEADER"

        # Original staged payload remains intact on disk after rejected promotion.
        tmp_file = tmp_path / "data" / "temp" / "uploads" / f"{upload_id}.tmp"
        assert tmp_file.exists()
        assert tmp_file.read_bytes() == non_pdf

    # Target and any parent `.promoting` directory/artifacts were never created.
    assert storage.permanent_file_exists(target_key) is False
    assert not (tmp_path / "data" / "documents" / target_key).parent.exists()
    assert list((tmp_path / "data" / "documents").rglob("*")) == []
    assert storage.cleanup_staged_payload(upload_id) is True
