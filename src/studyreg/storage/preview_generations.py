"""Attempt-specific immutable preview generation storage under `DATA_DIR/pages/`."""

from __future__ import annotations

import errno
import hashlib
import os
import uuid
from pathlib import Path

from studyreg.models.validators import validate_sha256_checksum
from studyreg.storage.exceptions import (
    ChecksumMismatchError,
    InvalidUploadError,
    StorageIOError,
    StoragePathError,
)
from studyreg.storage.locking import (
    SentinelFileLock,
    try_acquire_job_sentinel_lock,
    verify_held_job_lock,
)
from studyreg.storage.paths import (
    assert_regular_file_not_symlink,
    ensure_safe_root_directory,
    latest_subtree_mtime,
    parse_canonical_uuid,
    safe_remove_tree_under_root,
    safe_resolve_existing_under_root,
    safe_resolve_under_root,
    validate_page_number_value,
    validate_uuid_value,
)
from studyreg.storage.permanent import compute_regular_file_sha256, inspect_regular_file
from studyreg.storage.png import validate_png_file
from studyreg.storage.scanning import (
    BoundedGenerationScanResult,
    ResumableGenerationCursor,
    scan_nested_generation_batch,
)
from studyreg.storage.schemas import (
    DEFAULT_STREAM_CHUNK_BYTES,
    MAX_GENERATION_PAGE_NUMBER,
    PNG_MAGIC_HEADER,
    GenerationPageResult,
    PermanentVerificationResult,
    PreviewPageInspection,
)


def preview_generation_relative_dir(source_document_id: uuid.UUID, job_id: uuid.UUID) -> str:
    """Return canonical relative directory `pages/{source_document_id}/generations/{job_id}`."""
    doc_id = validate_uuid_value(source_document_id, label="source_document_id")
    validated_job = validate_uuid_value(job_id, label="job_id")
    return f"pages/{doc_id}/generations/{validated_job}"


def preview_generation_page_relative_key(
    source_document_id: uuid.UUID,
    job_id: uuid.UUID,
    page_number: int,
) -> str:
    """Return canonical PNG key `pages/{doc_id}/generations/{job_id}/page_{p:04d}.png`."""
    gen_dir = preview_generation_relative_dir(source_document_id, job_id)
    page = validate_page_number_value(page_number, max_page=MAX_GENERATION_PAGE_NUMBER)
    return f"{gen_dir}/page_{page:04d}.png"


def _safe_checksum(raw_checksum: str) -> str:
    try:
        return validate_sha256_checksum(raw_checksum)
    except ValueError as exc:
        raise ChecksumMismatchError(str(exc), error_code="INVALID_SHA256") from exc


class PreviewGenerationStore:
    """Manages immutable per-attempt preview generations under `DATA_DIR/pages/`."""

    def __init__(self, data_dir: Path, *, temp_storage_dir: Path) -> None:
        self._data_dir = data_dir
        self._temp_dir = temp_storage_dir

    def _copy_and_sync_to_promoting(
        self,
        source_path: Path,
        promoting_path: Path,
    ) -> tuple[str, int]:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        hasher = hashlib.sha256()
        total_bytes = 0
        dest_fd: int | None = None
        try:
            dest_fd = os.open(promoting_path, flags, 0o644)
            with source_path.open("rb") as src:
                while chunk := src.read(DEFAULT_STREAM_CHUNK_BYTES):
                    hasher.update(chunk)
                    total_bytes += len(chunk)
                    view = memoryview(chunk)
                    offset = 0
                    while offset < len(view):
                        offset += os.write(dest_fd, view[offset:])
            os.fsync(dest_fd)
        except OSError as exc:
            raise StorageIOError("Failed writing generation preview file.") from exc
        finally:
            if dest_fd is not None:
                try:
                    os.close(dest_fd)
                except OSError:
                    pass
        return hasher.hexdigest(), total_bytes

    def _publish_without_overwrite(
        self,
        *,
        promoting_path: Path,
        target_path: Path,
        storage_key: str,
    ) -> None:
        try:
            os.link(promoting_path, target_path)
            return
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.EACCES, errno.ENOSYS}:
                raise
            key_hash = hashlib.sha256(storage_key.encode("utf-8")).hexdigest()
            lock_path = (
                ensure_safe_root_directory(
                    self._temp_dir / "locks",
                    label="TEMP_STORAGE_DIR",
                )
                / f"publish_gen_{key_hash}.lock"
            )
            with SentinelFileLock(lock_path):
                if os.path.lexists(target_path):
                    raise FileExistsError("Target preview generation file already exists.") from exc
                os.replace(promoting_path, target_path)

    def promote_staged_page(
        self,
        *,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        staged_path: Path,
        expected_sha256: str | None = None,
        job_lock: SentinelFileLock,
    ) -> GenerationPageResult:
        """Promote a single staged page PNG into immutable `generations/{job_id}/`."""
        doc_id = validate_uuid_value(source_document_id, label="source_document_id")
        validated_job = validate_uuid_value(job_id, label="job_id")
        page = validate_page_number_value(page_number, max_page=MAX_GENERATION_PAGE_NUMBER)
        verify_held_job_lock(self._temp_dir, validated_job, job_lock)

        if not os.path.lexists(staged_path):
            raise InvalidUploadError("Staged page preview does not exist before promotion.")
        assert_regular_file_not_symlink(staged_path)

        staged_sha256, staged_size, has_png_header = inspect_regular_file(
            staged_path,
            expected_header=PNG_MAGIC_HEADER,
        )
        if staged_size <= 0:
            raise InvalidUploadError("Staged page preview must not be empty.")
        if not has_png_header or not validate_png_file(staged_path):
            raise InvalidUploadError(
                "Preview generation promotion requires a valid PNG image.",
                error_code="INVALID_PNG_HEADER",
            )
        if expected_sha256 is not None:
            norm_expected = _safe_checksum(expected_sha256)
            if staged_sha256 != norm_expected:
                raise ChecksumMismatchError("Staged preview SHA-256 does not match expectation.")

        ensure_safe_root_directory(self._data_dir, label="DATA_DIR")
        storage_key = preview_generation_page_relative_key(doc_id, validated_job, page)
        target_path = safe_resolve_under_root(self._data_dir, storage_key, root_label="DATA_DIR")

        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageIOError("Unable to create preview generation directory.") from exc

        target_path = safe_resolve_under_root(self._data_dir, storage_key, root_label="DATA_DIR")
        if os.path.lexists(target_path):
            raise InvalidUploadError(
                "Preview generation page already exists and cannot be overwritten.",
                error_code="GENERATION_PAGE_EXISTS",
            )

        promoting_key = (
            f"{preview_generation_relative_dir(doc_id, validated_job)}"
            f"/.promoting.{uuid.uuid4().hex}"
        )
        promoting_path = safe_resolve_under_root(
            self._data_dir,
            promoting_key,
            root_label="DATA_DIR",
        )
        try:
            written_sha256, written_size = self._copy_and_sync_to_promoting(
                staged_path,
                promoting_path,
            )
            if written_sha256 != staged_sha256 or written_size != staged_size:
                raise ChecksumMismatchError(
                    "Copied preview file failed integrity check before publish."
                )
            self._publish_without_overwrite(
                promoting_path=promoting_path,
                target_path=target_path,
                storage_key=storage_key,
            )
        except FileExistsError as exc:
            raise InvalidUploadError(
                "Preview generation page already exists and cannot be overwritten.",
                error_code="GENERATION_PAGE_EXISTS",
            ) from exc
        except OSError as exc:
            raise StorageIOError("Failed to publish preview generation file.") from exc
        finally:
            if os.path.lexists(promoting_path) and not promoting_path.is_symlink():
                try:
                    promoting_path.unlink()
                except OSError:
                    pass

        return GenerationPageResult(
            source_document_id=doc_id,
            job_id=validated_job,
            page_number=page,
            storage_key=storage_key,
            sha256=staged_sha256,
            size_bytes=staged_size,
        )

    def generation_exists(self, source_document_id: uuid.UUID, job_id: uuid.UUID) -> bool:
        """Return True iff `DATA_DIR/pages/{doc_id}/generations/{job_id}/` exists as a dir."""
        rel_dir = preview_generation_relative_dir(source_document_id, job_id)
        target = safe_resolve_existing_under_root(self._data_dir, rel_dir, root_label="DATA_DIR")
        if target is None:
            return False
        return os.path.lexists(target) and not target.is_symlink() and target.is_dir()

    def verify_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str,
    ) -> PermanentVerificationResult:
        """Verify an existing generation preview PNG against `expected_sha256`."""
        norm_expected = _safe_checksum(expected_sha256)
        storage_key = preview_generation_page_relative_key(source_document_id, job_id, page_number)
        target = safe_resolve_under_root(self._data_dir, storage_key, root_label="DATA_DIR")
        if not os.path.lexists(target):
            return PermanentVerificationResult(
                storage_key=storage_key,
                exists=False,
                expected_sha256=norm_expected,
                actual_sha256=None,
                checksum_matches=False,
                size_bytes=None,
            )
        assert_regular_file_not_symlink(target)
        actual_sha256, size_bytes = compute_regular_file_sha256(target)
        return PermanentVerificationResult(
            storage_key=storage_key,
            exists=True,
            expected_sha256=norm_expected,
            actual_sha256=actual_sha256,
            checksum_matches=(actual_sha256 == norm_expected),
            size_bytes=size_bytes,
        )

    def read_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
    ) -> bytes:
        """Read bytes of a committed preview generation PNG safely."""
        storage_key = preview_generation_page_relative_key(source_document_id, job_id, page_number)
        target = safe_resolve_under_root(self._data_dir, storage_key, root_label="DATA_DIR")
        assert_regular_file_not_symlink(target)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise StorageIOError("Failed to read preview generation file.") from exc

    def inspect_generation_page(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        page_number: int,
        *,
        expected_sha256: str | None = None,
    ) -> PreviewPageInspection:
        """Inspect existence, valid PNG structure, and optional SHA-256 of a generation page."""
        norm_expected = _safe_checksum(expected_sha256) if expected_sha256 is not None else None
        storage_key = preview_generation_page_relative_key(source_document_id, job_id, page_number)
        target = safe_resolve_existing_under_root(
            self._data_dir, storage_key, root_label="DATA_DIR"
        )
        if target is None or not os.path.lexists(target):
            return PreviewPageInspection(
                storage_key=storage_key,
                exists=False,
                is_valid_png=False,
                expected_sha256=norm_expected,
                actual_sha256=None,
                checksum_matches=False if norm_expected is not None else None,
                size_bytes=None,
            )
        assert_regular_file_not_symlink(target)
        actual_sha256, size_bytes, has_png_header = inspect_regular_file(
            target,
            expected_header=PNG_MAGIC_HEADER,
        )
        valid_png = size_bytes > 0 and has_png_header and validate_png_file(target)
        checksum_matches = (actual_sha256 == norm_expected) if norm_expected is not None else None
        return PreviewPageInspection(
            storage_key=storage_key,
            exists=True,
            is_valid_png=valid_png,
            expected_sha256=norm_expected,
            actual_sha256=actual_sha256,
            checksum_matches=checksum_matches,
            size_bytes=size_bytes,
        )

    def list_generation_entries(self) -> list[tuple[uuid.UUID, uuid.UUID, float]]:
        """List `pages/{doc_id}/generations/{job_id}` dirs as `(doc_id, job_id, mtime)`."""
        pages_dir = self._data_dir / "pages"
        if not os.path.lexists(pages_dir) or pages_dir.is_symlink() or not pages_dir.is_dir():
            return []

        entries: list[tuple[uuid.UUID, uuid.UUID, float]] = []
        try:
            with os.scandir(pages_dir) as doc_it:
                for doc_entry in doc_it:
                    if doc_entry.is_symlink() or not doc_entry.is_dir(follow_symlinks=False):
                        continue
                    doc_id = parse_canonical_uuid(doc_entry.name)
                    if doc_id is None:
                        continue
                    gens_dir = Path(doc_entry.path) / "generations"
                    if (
                        not os.path.lexists(gens_dir)
                        or gens_dir.is_symlink()
                        or not gens_dir.is_dir()
                    ):
                        continue
                    with os.scandir(gens_dir) as gen_it:
                        for gen_entry in gen_it:
                            if gen_entry.is_symlink() or not gen_entry.is_dir(
                                follow_symlinks=False
                            ):
                                continue
                            job_id = parse_canonical_uuid(gen_entry.name)
                            if job_id is None:
                                continue
                            mtime = latest_subtree_mtime(Path(gen_entry.path))
                            entries.append((doc_id, job_id, mtime))
        except StoragePathError:
            raise
        except OSError as exc:
            raise StorageIOError("Unable to scan preview generation directories.") from exc
        entries.sort(key=lambda item: (item[2], str(item[0]), str(item[1])))
        return entries

    def scan_generation_batch(
        self,
        *,
        cursor: ResumableGenerationCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedGenerationScanResult:
        """Incrementally examine up to `limit` generations within entry and open budgets."""
        return scan_nested_generation_batch(
            self._data_dir / "pages",
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
        )

    def cleanup_unreferenced_generation(
        self,
        source_document_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Delete an unreferenced preview generation only under valid `jobs/{job_id}.lock`."""
        doc_id = validate_uuid_value(source_document_id, label="source_document_id")
        validated_job = validate_uuid_value(job_id, label="job_id")
        rel_dir = preview_generation_relative_dir(doc_id, validated_job)

        if job_lock is not None:
            verify_held_job_lock(self._temp_dir, validated_job, job_lock)
            return safe_remove_tree_under_root(
                self._data_dir,
                rel_dir,
                root_label="DATA_DIR",
            )

        acquired = try_acquire_job_sentinel_lock(self._temp_dir, validated_job)
        if acquired is None:
            return False
        try:
            return safe_remove_tree_under_root(
                self._data_dir,
                rel_dir,
                root_label="DATA_DIR",
            )
        finally:
            acquired.release()
