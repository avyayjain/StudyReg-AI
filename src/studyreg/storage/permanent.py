"""Immutable permanent source PDF storage and cross-volume-safe promotion."""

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
)
from studyreg.storage.locking import SentinelFileLock
from studyreg.storage.paths import (
    assert_regular_file_not_symlink,
    ensure_safe_root_directory,
    safe_resolve_under_root,
    validate_relative_storage_key,
)
from studyreg.storage.schemas import (
    DEFAULT_STREAM_CHUNK_BYTES,
    PDF_MAGIC_HEADER,
    PermanentVerificationResult,
    PromotionResult,
    PromotionStatus,
)


def inspect_regular_file(
    path: Path,
    *,
    expected_header: bytes = PDF_MAGIC_HEADER,
) -> tuple[str, int, bool]:
    """Stream-hash a regular non-symlink file and check whether it starts with `expected_header`."""
    assert_regular_file_not_symlink(path)
    hasher = hashlib.sha256()
    total_bytes = 0
    header = bytearray()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(DEFAULT_STREAM_CHUNK_BYTES):
                if len(header) < len(expected_header):
                    needed = len(expected_header) - len(header)
                    header.extend(chunk[:needed])
                hasher.update(chunk)
                total_bytes += len(chunk)
    except OSError as exc:
        raise StorageIOError("Failed reading file during SHA-256 verification.") from exc
    has_expected_header = bytes(header[: len(expected_header)]) == expected_header
    return hasher.hexdigest(), total_bytes, has_expected_header


def _inspect_regular_file(path: Path) -> tuple[str, int, bool]:
    """Stream-hash a regular non-symlink file and inspect whether it starts with `%PDF-`."""
    return inspect_regular_file(path, expected_header=PDF_MAGIC_HEADER)


def compute_regular_file_sha256(path: Path) -> tuple[str, int]:
    """Stream-hash a regular non-symlink file and return `(hex_sha256, size_bytes)`."""
    sha256, total_bytes, _ = inspect_regular_file(path, expected_header=b"")
    return sha256, total_bytes


def _safe_checksum(raw_checksum: str) -> str:
    try:
        return validate_sha256_checksum(raw_checksum)
    except ValueError as exc:
        raise ChecksumMismatchError(str(exc), error_code="INVALID_SHA256") from exc


class PermanentDocumentStore:
    """Immutable storage under `DOCUMENT_STORAGE_DIR` without overwrite semantics."""

    def __init__(
        self,
        document_storage_dir: Path,
        *,
        fallback_lock_dir: Path | None = None,
    ) -> None:
        self._doc_dir = document_storage_dir
        self._fallback_lock_dir = fallback_lock_dir

    def exists(self, storage_key: str) -> bool:
        """Return True iff `storage_key` resolves to an existing regular file under root."""
        target = safe_resolve_under_root(
            self._doc_dir,
            storage_key,
            root_label="DOCUMENT_STORAGE_DIR",
        )
        if not os.path.lexists(target):
            return False
        assert_regular_file_not_symlink(target)
        return True

    def resolve_path(self, storage_key: str) -> Path:
        """Resolve a permanent PDF path inside DOCUMENT_STORAGE_DIR without modifying it."""
        validated_key = validate_relative_storage_key(storage_key)
        target = safe_resolve_under_root(
            self._doc_dir,
            validated_key,
            root_label="DOCUMENT_STORAGE_DIR",
        )
        if not os.path.lexists(target):
            raise StorageIOError("Permanent source PDF does not exist.")
        assert_regular_file_not_symlink(target)
        return target

    def verify(self, storage_key: str, *, expected_sha256: str) -> PermanentVerificationResult:
        """Verify an existing permanent document's SHA-256 without modifying disk state."""
        normalized_expected = _safe_checksum(expected_sha256)
        validated_key = validate_relative_storage_key(storage_key)
        target = safe_resolve_under_root(
            self._doc_dir,
            validated_key,
            root_label="DOCUMENT_STORAGE_DIR",
        )
        if not os.path.lexists(target):
            return PermanentVerificationResult(
                storage_key=validated_key,
                exists=False,
                expected_sha256=normalized_expected,
                actual_sha256=None,
                checksum_matches=False,
                size_bytes=None,
            )

        actual_sha256, size_bytes = compute_regular_file_sha256(target)
        return PermanentVerificationResult(
            storage_key=validated_key,
            exists=True,
            expected_sha256=normalized_expected,
            actual_sha256=actual_sha256,
            checksum_matches=actual_sha256 == normalized_expected,
            size_bytes=size_bytes,
        )

    def _duplicate_or_conflict_result(
        self,
        *,
        upload_id: uuid.UUID,
        storage_key: str,
        target_path: Path,
        staged_sha256: str,
    ) -> PromotionResult:
        existing_sha256, existing_size = compute_regular_file_sha256(target_path)
        if existing_sha256 == staged_sha256:
            return PromotionResult(
                upload_id=upload_id,
                storage_key=storage_key,
                status=PromotionStatus.DUPLICATE_IDENTICAL,
                created=False,
                sha256=staged_sha256,
                existing_sha256=existing_sha256,
                size_bytes=existing_size,
            )
        return PromotionResult(
            upload_id=upload_id,
            storage_key=storage_key,
            status=PromotionStatus.CONFLICT_CHECKSUM_MISMATCH,
            created=False,
            sha256=staged_sha256,
            existing_sha256=existing_sha256,
            size_bytes=existing_size,
        )

    def _publish_within_destination(
        self,
        promoting_path: Path,
        target_path: Path,
        storage_key: str,
    ) -> None:
        """Publish `promoting_path` to `target_path` on the same volume without overwrite."""
        if os.name == "nt":
            # On Windows, os.rename (MoveFileW without replace flag) fails atomically with
            # FileExistsError when target_path exists, never overwriting permanent files.
            os.rename(promoting_path, target_path)
            return

        try:
            # On POSIX, hard-linking inside the destination directory fails atomically with EEXIST.
            os.link(promoting_path, target_path)
            return
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.EACCES, errno.ENOSYS}:
                raise
            # Rare fallback on filesystems disabling hardlinks: serialize via sentinel lock
            # under TEMP_STORAGE_DIR so DOCUMENT_STORAGE_DIR remains artifact-clean.
            if self._fallback_lock_dir is None:
                raise
            key_hash = hashlib.sha256(storage_key.encode("utf-8")).hexdigest()
            lock_path = (
                ensure_safe_root_directory(
                    self._fallback_lock_dir,
                    label="TEMP_STORAGE_DIR",
                )
                / f"publish_{key_hash}.lock"
            )
            with SentinelFileLock(lock_path):
                if os.path.lexists(target_path):
                    raise FileExistsError("Target permanent document already exists.") from exc
                os.replace(promoting_path, target_path)

    def promote_staged_file(
        self,
        *,
        upload_id: uuid.UUID,
        staged_path: Path,
        staged_size_bytes: int,
        staged_sha256: str,
        target_storage_key: str,
        expected_sha256: str | None = None,
    ) -> PromotionResult:
        """Safely copy into destination volume, verify SHA-256, and publish without overwrite."""
        validated_key = validate_relative_storage_key(target_storage_key)
        norm_staged = _safe_checksum(staged_sha256)
        if expected_sha256 is not None:
            norm_expected = _safe_checksum(expected_sha256)
            if norm_expected != norm_staged:
                raise ChecksumMismatchError("Expected SHA-256 does not match staged upload digest.")

        if not os.path.lexists(staged_path):
            raise InvalidUploadError("Staged payload file is missing before promotion.")

        actual_staged_sha256, actual_staged_size, has_pdf_header = _inspect_regular_file(
            staged_path
        )
        if actual_staged_sha256 != norm_staged or actual_staged_size != staged_size_bytes:
            raise ChecksumMismatchError("Staged payload integrity check failed before promotion.")
        if actual_staged_size <= 0 or not has_pdf_header:
            raise InvalidUploadError(
                "Permanent promotion requires a non-empty payload with a valid '%PDF-' header.",
                error_code="INVALID_PDF_HEADER",
            )

        ensure_safe_root_directory(self._doc_dir, label="DOCUMENT_STORAGE_DIR")
        target_path = safe_resolve_under_root(
            self._doc_dir,
            validated_key,
            root_label="DOCUMENT_STORAGE_DIR",
        )
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageIOError("Unable to initialize permanent document directory.") from exc

        # Re-validate destination path after mkdir to block symlink race on parents.
        target_path = safe_resolve_under_root(
            self._doc_dir,
            validated_key,
            root_label="DOCUMENT_STORAGE_DIR",
        )

        if os.path.lexists(target_path):
            return self._duplicate_or_conflict_result(
                upload_id=upload_id,
                storage_key=validated_key,
                target_path=target_path,
                staged_sha256=actual_staged_sha256,
            )

        promoting_name = f".{target_path.name}.{uuid.uuid4().hex}.promoting"
        promoting_path = target_path.parent / promoting_name

        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY

        dest_fd: int | None = None
        copy_hasher = hashlib.sha256()
        copied_bytes = 0
        try:
            dest_fd = os.open(promoting_path, flags, 0o600)
            with staged_path.open("rb") as src_handle:
                while chunk := src_handle.read(DEFAULT_STREAM_CHUNK_BYTES):
                    view = memoryview(chunk)
                    offset = 0
                    while offset < len(view):
                        written = os.write(dest_fd, view[offset:])
                        if written <= 0:
                            raise StorageIOError("Incomplete write during destination promotion.")
                        offset += written
                    copy_hasher.update(view)
                    copied_bytes += len(view)
            os.fsync(dest_fd)
            os.close(dest_fd)
            dest_fd = None

            if (
                copy_hasher.hexdigest() != actual_staged_sha256
                or copied_bytes != actual_staged_size
            ):
                raise ChecksumMismatchError("Destination staged copy SHA-256 verification failed.")

            try:
                self._publish_within_destination(promoting_path, target_path, validated_key)
            except FileExistsError:
                return self._duplicate_or_conflict_result(
                    upload_id=upload_id,
                    storage_key=validated_key,
                    target_path=target_path,
                    staged_sha256=actual_staged_sha256,
                )

            return PromotionResult(
                upload_id=upload_id,
                storage_key=validated_key,
                status=PromotionStatus.PROMOTED,
                created=True,
                sha256=actual_staged_sha256,
                existing_sha256=None,
                size_bytes=actual_staged_size,
            )
        except (ChecksumMismatchError, InvalidUploadError, StorageIOError):
            raise
        except OSError as exc:
            raise StorageIOError("Failed promoting PDF to permanent document storage.") from exc
        finally:
            if dest_fd is not None:
                try:
                    os.close(dest_fd)
                except OSError:
                    pass
            if os.path.lexists(promoting_path):
                try:
                    promoting_path.unlink()
                except OSError:
                    pass
