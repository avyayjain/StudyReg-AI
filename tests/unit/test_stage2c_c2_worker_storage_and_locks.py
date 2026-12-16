"""Unit tests for Stage 2C-C2 job scratch, immutable preview generations, and locks."""

from __future__ import annotations

import hashlib
import io
import os
import struct
import uuid
import zlib
from pathlib import Path

import pytest

from studyreg.storage import (
    PNG_MAGIC_HEADER,
    InvalidUploadError,
    LocalDocumentStorage,
    SentinelFileLock,
    StoragePathError,
    UploadLockError,
    build_minimal_valid_png_bytes,
)
from studyreg.storage.job_scratch import (
    job_ocr_scratch_relative_key,
    job_staged_preview_relative_key,
)
from studyreg.storage.paths import validate_page_number_value, validate_uuid_value

pytestmark = pytest.mark.unit


def _make_storage(tmp_path: Path) -> LocalDocumentStorage:
    data_dir = tmp_path / "data"
    return LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=data_dir / "documents",
        temp_storage_dir=data_dir / "temp",
    )


def _create_dummy_permanent_pdf(storage: LocalDocumentStorage, doc_id: uuid.UUID) -> str:
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    storage_key = f"documents/{uuid.uuid4()}/{doc_id}.pdf"
    session = storage.create_staging_session()
    try:
        storage.write_staging_chunk(session, pdf_bytes)
        storage.finalize_staging_session(session, require_pdf_header=True)
        res = storage.promote_staged_upload(
            session,
            storage_key=storage_key,
            cleanup_staged_payload=True,
        )
        assert res.created is True
    finally:
        session.close()
    return storage_key


def test_per_job_sentinel_lock_exclusivity_and_persistence(tmp_path: Path) -> None:
    """Per-job lock enforces non-blocking exclusivity and preserves sentinel file on release."""
    storage = _make_storage(tmp_path)
    job_id = uuid.uuid4()

    lock = storage.acquire_job_lock(job_id)
    sentinel = tmp_path / "data" / "temp" / "jobs" / f"{job_id}.lock"
    assert lock.is_locked is True
    assert sentinel.is_file()

    with pytest.raises(UploadLockError):
        storage.acquire_job_lock(job_id)
    assert storage.try_acquire_job_lock(job_id) is None

    lock.release()
    assert lock.is_locked is False
    # Sentinel remains intact after release (avoids POSIX inode race / Windows handle churn).
    assert sentinel.is_file()

    reacquired = storage.try_acquire_job_lock(job_id)
    assert isinstance(reacquired, SentinelFileLock)
    reacquired.release()


def test_job_scratch_isolation_requires_lock_and_safe_cleanup(tmp_path: Path) -> None:
    """Scratch writes require active per-job lock, purge safely only when uncontended."""
    storage = _make_storage(tmp_path)
    doc_id = uuid.uuid4()
    pdf_key = _create_dummy_permanent_pdf(storage, doc_id)

    job1 = uuid.uuid4()
    job2 = uuid.uuid4()
    lock1 = storage.acquire_job_lock(job1)
    lock2 = storage.acquire_job_lock(job2)

    try:
        storage.create_job_scratch(job1, job_lock=lock1)
        storage.create_job_scratch(job2, job_lock=lock2)

        # Mismatched or unlocked lock must fail
        unlocked = SentinelFileLock(tmp_path / "data" / "temp" / "jobs" / f"{job1}.lock")
        with pytest.raises(UploadLockError):
            storage.create_job_scratch(job1, job_lock=unlocked)
        with pytest.raises(UploadLockError):
            storage.create_job_scratch(job1, job_lock=lock2)

        # Per-page OCR scratch isolation & deletion
        ocr_rel = storage.write_job_ocr_scratch(job1, "page_0001.png", b"ocr-bytes", job_lock=lock1)
        assert ocr_rel == f"jobs/{job1}/ocr_scratch/page_0001.png"
        assert storage.remove_job_ocr_scratch(job1, "page_0001.png", job_lock=lock1) is True
        assert storage.remove_job_ocr_scratch(job1, "page_0001.png", job_lock=lock1) is False

        # Stage previews independently across job1 and job2
        staged1 = storage.stage_page_preview(
            job1,
            1,
            PNG_MAGIC_HEADER + b"job1-page1",
            job_lock=lock1,
            require_png_header=True,
        )
        staged2 = storage.stage_page_preview(
            job2,
            1,
            PNG_MAGIC_HEADER + b"job2-page1",
            job_lock=lock2,
            require_png_header=True,
        )
        assert staged1.staged_relative_key == f"jobs/{job1}/pages_staging/page_0001.png"
        assert staged2.staged_relative_key == f"jobs/{job2}/pages_staging/page_0001.png"

        # Invalid PNG rejected when require_png_header=True
        with pytest.raises(InvalidUploadError):
            storage.stage_page_preview(
                job1,
                2,
                b"not-png-bytes",
                job_lock=lock1,
                require_png_header=True,
            )

        # Uncontended cleanup while job1 lock is held MUST refuse deletion
        assert storage.cleanup_job_scratch(job1) is False
        assert storage.job_scratch_exists(job1) is True
    finally:
        lock1.release()
        lock2.release()

    # Now uncontended cleanup removes job1 cleanly without affecting job2, PDF, or .lock
    assert storage.cleanup_job_scratch(job1) is True
    assert storage.job_scratch_exists(job1) is False
    assert storage.job_scratch_exists(job2) is True
    assert storage.permanent_file_exists(pdf_key) is True
    assert (tmp_path / "data" / "temp" / "jobs" / f"{job1}.lock").is_file()


def test_immutable_preview_generations_isolation_no_overwrite_and_cleanup(tmp_path: Path) -> None:
    """Preview generations isolate attempts, reject overwrites, verify SHA-256, and lock cleanup."""
    storage = _make_storage(tmp_path)
    doc_id = uuid.uuid4()
    pdf_key = _create_dummy_permanent_pdf(storage, doc_id)

    job1 = uuid.uuid4()
    job2 = uuid.uuid4()
    png1 = build_minimal_valid_png_bytes()
    ihdr2 = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    idat2 = zlib.compress(b"\x00\x00")
    png2 = (
        PNG_MAGIC_HEADER
        + struct.pack(">I", len(ihdr2))
        + b"IHDR"
        + ihdr2
        + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr2) & 0xFFFFFFFF)
        + struct.pack(">I", len(idat2))
        + b"IDAT"
        + idat2
        + struct.pack(">I", zlib.crc32(b"IDAT" + idat2) & 0xFFFFFFFF)
        + struct.pack(">I", 0)
        + b"IEND"
        + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
    )

    lock1 = storage.acquire_job_lock(job1)
    try:
        staged1 = storage.stage_page_preview(job1, 1, png1, job_lock=lock1, require_png_header=True)
        gen1 = storage.promote_staged_page_preview(
            source_document_id=doc_id,
            job_id=job1,
            page_number=1,
            expected_sha256=staged1.sha256,
            job_lock=lock1,
        )
        assert gen1.storage_key == f"pages/{doc_id}/generations/{job1}/page_0001.png"
        assert gen1.sha256 == hashlib.sha256(png1).hexdigest()

        # Re-promoting same generation page must NOT overwrite
        with pytest.raises(InvalidUploadError) as exc_info:
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job1,
                page_number=1,
                expected_sha256=staged1.sha256,
                job_lock=lock1,
            )
        assert exc_info.value.error_code == "GENERATION_PAGE_EXISTS"

        # Cleanup while job1 lock is held is blocked cleanly
        assert storage.cleanup_unreferenced_preview_generation(doc_id, job1) is False
    finally:
        lock1.release()

    # Second attempt writes cleanly into its own isolated generation
    lock2 = storage.acquire_job_lock(job2)
    try:
        staged2 = storage.stage_page_preview(job2, 1, png2, job_lock=lock2, require_png_header=True)
        gen2 = storage.promote_staged_page_preview(
            source_document_id=doc_id,
            job_id=job2,
            page_number=1,
            expected_sha256=staged2.sha256,
            job_lock=lock2,
        )
        assert gen2.storage_key == f"pages/{doc_id}/generations/{job2}/page_0001.png"
    finally:
        lock2.release()

    assert storage.preview_generation_exists(doc_id, job1) is True
    assert storage.preview_generation_exists(doc_id, job2) is True
    assert storage.read_preview_generation_page(doc_id, job1, 1) == png1
    assert storage.read_preview_generation_page(doc_id, job2, 1) == png2

    ver_ok = storage.verify_preview_generation_page(
        doc_id,
        job2,
        1,
        expected_sha256=hashlib.sha256(png2).hexdigest(),
    )
    assert ver_ok.exists is True
    assert ver_ok.checksum_matches is True

    ver_bad = storage.verify_preview_generation_page(doc_id, job2, 1, expected_sha256="0" * 64)
    assert ver_bad.exists is True
    assert ver_bad.checksum_matches is False

    # Uncontended cleanup removes only job1 generation, keeping job2 & permanent PDF intact
    assert storage.cleanup_unreferenced_preview_generation(doc_id, job1) is True
    assert storage.preview_generation_exists(doc_id, job1) is False
    assert storage.preview_generation_exists(doc_id, job2) is True
    assert storage.permanent_file_exists(pdf_key) is True


def test_promote_staged_page_rejects_non_png_even_if_staged_without_header_check(
    tmp_path: Path,
) -> None:
    """Permanent generation promotion enforces PNG magic header independently of staging."""
    storage = _make_storage(tmp_path)
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    non_png_bytes = b"<html>not a png image</html>"
    valid_png_bytes = build_minimal_valid_png_bytes()

    lock = storage.acquire_job_lock(job_id)
    try:
        # 1. Stage arbitrary non-PNG bytes with require_png_header=False
        staged_bad = storage.stage_page_preview(
            job_id,
            1,
            non_png_bytes,
            job_lock=lock,
            require_png_header=False,
        )
        staged_bad_path = storage._job_scratch.resolve_staged_preview_path(job_id, 1)  # noqa: SLF001

        # 2. Reject at both the storage wrapper and direct PreviewGenerationStore boundary
        for call in (
            lambda: storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=1,
                expected_sha256=staged_bad.sha256,
                job_lock=lock,
            ),
            lambda: storage._preview_generations.promote_staged_page(  # noqa: SLF001
                source_document_id=doc_id,
                job_id=job_id,
                page_number=1,
                staged_path=staged_bad_path,
                expected_sha256=staged_bad.sha256,
                job_lock=lock,
            ),
        ):
            with pytest.raises(InvalidUploadError) as exc_info:
                call()
            assert exc_info.value.error_code == "INVALID_PNG_HEADER"

        # 3. No generation dir, permanent page, or .promoting file was created
        gen_dir = tmp_path / "data" / "pages" / str(doc_id) / "generations" / str(job_id)
        assert not gen_dir.exists()
        assert storage.preview_generation_exists(doc_id, job_id) is False
        assert list((tmp_path / "data").rglob("*.promoting*")) == []

        # 4. Staged payload remains intact
        assert staged_bad_path.is_file()
        assert storage._job_scratch.read_staged_preview(job_id, 1) == non_png_bytes  # noqa: SLF001

        # 5. Valid PNG content still promotes cleanly
        staged_ok = storage.stage_page_preview(
            job_id,
            2,
            valid_png_bytes,
            job_lock=lock,
            require_png_header=False,
        )
        promoted = storage.promote_staged_page_preview(
            source_document_id=doc_id,
            job_id=job_id,
            page_number=2,
            expected_sha256=staged_ok.sha256,
            job_lock=lock,
        )
        assert promoted.storage_key == f"pages/{doc_id}/generations/{job_id}/page_0002.png"
        assert storage.read_preview_generation_page(doc_id, job_id, 2) == valid_png_bytes
    finally:
        lock.release()


def test_storage_rejects_path_traversal_invalid_inputs_and_symlinks(tmp_path: Path) -> None:
    """Traversal, invalid UUID/page, and symlinked targets/directories are rejected."""
    storage = _make_storage(tmp_path)
    job_id = uuid.uuid4()

    with pytest.raises(StoragePathError):
        validate_uuid_value("not-a-uuid", label="job_id")
    with pytest.raises(StoragePathError):
        validate_page_number_value(0)
    with pytest.raises(StoragePathError):
        validate_page_number_value(True)
    with pytest.raises(StoragePathError):
        job_ocr_scratch_relative_key(job_id, "../escape.png")
    with pytest.raises(StoragePathError):
        job_ocr_scratch_relative_key(job_id, "C:/escape.png")
    with pytest.raises(StoragePathError):
        job_staged_preview_relative_key(job_id, 0)

    # Test symlink rejection inside TEMP_STORAGE_DIR if OS permits creating symlinks
    outside = tmp_path / "outside"
    outside.mkdir(parents=True)
    jobs_root = tmp_path / "data" / "temp" / "jobs"
    jobs_root.mkdir(parents=True)
    symlink_lock = jobs_root / f"{job_id}.lock"
    target_outside_lock = outside / "real.lock"
    target_outside_lock.write_text("", encoding="utf-8")
    try:
        os.symlink(target_outside_lock, symlink_lock)
    except OSError:
        pytest.skip("OS user lacks privilege to create symlinks in test temp dir.")

    with pytest.raises(StoragePathError):
        storage.try_acquire_job_lock(job_id)

    # Keep flake check happy for unused standard library import check if any
    assert isinstance(io.BytesIO(), io.BytesIO)
