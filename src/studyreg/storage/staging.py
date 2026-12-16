"""Upload staging management with streaming SHA-256, size bounds, and sentinel locks."""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from studyreg.storage.exceptions import (
    InvalidUploadError,
    StorageIOError,
    UploadLockError,
    UploadSizeLimitError,
)
from studyreg.storage.locking import (
    DryRunLockStatus,
    SentinelFileLock,
    acquire_upload_sentinel_lock,
    probe_upload_sentinel_lock_read_only,
    try_acquire_upload_sentinel_lock,
)
from studyreg.storage.paths import (
    assert_regular_file_not_symlink,
    ensure_safe_root_directory,
    parse_canonical_uuid,
    safe_resolve_under_root,
)
from studyreg.storage.scanning import (
    BoundedUploadScanResult,
    ResumableDirCursor,
    scan_uuid_tmp_batch,
)
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    DEFAULT_STREAM_CHUNK_BYTES,
    PDF_MAGIC_HEADER,
    StagedUploadMetadata,
    StagingWriteResult,
)


def _unlink_if_regular_file(path: Path) -> bool:
    """Safely remove a temporary file only if it exists and is not a symlink."""
    if not os.path.lexists(path):
        return False
    assert_regular_file_not_symlink(path)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StorageIOError("Failed to remove temporary upload payload.") from exc


class LocalUploadStagingSession:
    """Exclusive, stream-buffered local staging session for a single PDF upload."""

    def __init__(
        self,
        *,
        upload_id: uuid.UUID,
        lock: SentinelFileLock,
        payload_path: Path,
        payload_fd: int,
        max_bytes: int,
    ) -> None:
        self._upload_id = upload_id
        self._lock = lock
        self._payload_path = payload_path
        self._payload_fd: int | None = payload_fd
        self._max_bytes = max_bytes
        self._bytes_written = 0
        self._hasher = hashlib.sha256()
        self._header_prefix = bytearray()
        self._finalized = False
        self._closed = False
        self._payload_removed = False
        self._final_sha256: str | None = None

    @property
    def upload_id(self) -> uuid.UUID:
        return self._upload_id

    @property
    def payload_path(self) -> Path:
        """Internal path reference for local promotion; never expose in public API errors."""
        return self._payload_path

    @property
    def metadata(self) -> StagedUploadMetadata:
        return StagedUploadMetadata(
            upload_id=self._upload_id,
            size_bytes=self._bytes_written,
            sha256=self._final_sha256 or self._hasher.hexdigest(),
            finalized=self._finalized,
            has_pdf_header=bytes(self._header_prefix[: len(PDF_MAGIC_HEADER)]) == PDF_MAGIC_HEADER,
            payload_exists=not self._payload_removed and os.path.lexists(self._payload_path),
        )

    def _close_payload_fd(self) -> None:
        fd = self._payload_fd
        if fd is None:
            return
        self._payload_fd = None
        try:
            os.close(fd)
        except OSError:
            pass

    def write_chunk(self, data: bytes) -> StagingWriteResult:
        """Write an incremental chunk to the temporary payload while hashing and bounding size."""
        if self._closed:
            raise InvalidUploadError("Staging session is already closed.")
        if self._finalized:
            raise InvalidUploadError("Staging session is already finalized.")
        if self._payload_removed or self._payload_fd is None:
            raise InvalidUploadError("Staging payload descriptor is unavailable.")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise InvalidUploadError("Uploaded chunk must be bytes-like.")

        view = memoryview(data)
        chunk_len = len(view)
        if chunk_len == 0:
            return StagingWriteResult(
                upload_id=self._upload_id,
                bytes_written=0,
                total_bytes=self._bytes_written,
            )

        if self._bytes_written + chunk_len > self._max_bytes:
            self.cleanup_payload()
            raise UploadSizeLimitError(
                f"Upload exceeds configured maximum limit of {self._max_bytes} bytes."
            )

        offset = 0
        try:
            while offset < chunk_len:
                written = os.write(self._payload_fd, view[offset:])
                if written <= 0:
                    raise StorageIOError("Incomplete write while staging upload payload.")
                offset += written
        except StorageIOError:
            self.cleanup_payload()
            raise
        except OSError as exc:
            self.cleanup_payload()
            raise StorageIOError("Failed writing streamed upload chunk.") from exc

        if len(self._header_prefix) < len(PDF_MAGIC_HEADER):
            needed = len(PDF_MAGIC_HEADER) - len(self._header_prefix)
            self._header_prefix.extend(view[:needed])

        self._hasher.update(view)
        self._bytes_written += chunk_len
        return StagingWriteResult(
            upload_id=self._upload_id,
            bytes_written=chunk_len,
            total_bytes=self._bytes_written,
        )

    def finalize(self, *, require_pdf_header: bool = True) -> StagedUploadMetadata:
        """Flush, sync, and validate the staged PDF before closing the write handle."""
        if self._closed:
            raise InvalidUploadError("Staging session is already closed.")
        if self._payload_removed:
            raise InvalidUploadError("Staged payload has already been removed.")
        if self._finalized:
            return self.metadata

        if self._bytes_written <= 0:
            self.cleanup_payload()
            raise InvalidUploadError("Uploaded payload cannot be empty.")

        has_pdf_header = bytes(self._header_prefix[: len(PDF_MAGIC_HEADER)]) == PDF_MAGIC_HEADER
        if require_pdf_header and not has_pdf_header:
            self.cleanup_payload()
            raise InvalidUploadError("Uploaded payload is missing a valid '%PDF-' header.")

        fd = self._payload_fd
        if fd is None:
            raise InvalidUploadError("Staging payload descriptor is closed.")

        try:
            os.fsync(fd)
        except OSError as exc:
            self.cleanup_payload()
            raise StorageIOError("Failed to flush staged upload payload to disk.") from exc
        finally:
            self._close_payload_fd()

        self._final_sha256 = self._hasher.hexdigest()
        self._finalized = True
        return self.metadata

    def cleanup_payload(self) -> bool:
        """Delete only the temporary `.tmp` file; never unlink the active `.lock` sentinel."""
        self._close_payload_fd()
        removed = _unlink_if_regular_file(self._payload_path)
        self._payload_removed = True
        return removed

    def close(self) -> None:
        """Close open write handle and release the exclusive sentinel lock."""
        if self._closed:
            return
        self._closed = True
        try:
            self._close_payload_fd()
        finally:
            self._lock.release()

    def __enter__(self) -> LocalUploadStagingSession:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        try:
            if exc_type is not None:
                self.cleanup_payload()
        finally:
            self.close()


class UploadStagingManager:
    """Manages locked temporary PDF uploads under `TEMP_STORAGE_DIR/uploads/`."""

    def __init__(
        self,
        temp_storage_dir: Path,
        *,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    ) -> None:
        if max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be a positive integer.")
        self._temp_dir = temp_storage_dir
        self._max_upload_bytes = max_upload_bytes

    @property
    def max_upload_bytes(self) -> int:
        return self._max_upload_bytes

    def _lock_relative_key(self, upload_id: uuid.UUID) -> str:
        return f"uploads/{upload_id}.lock"

    def _payload_relative_key(self, upload_id: uuid.UUID) -> str:
        return f"uploads/{upload_id}.tmp"

    def create_session(
        self,
        upload_id: uuid.UUID | None = None,
        *,
        max_bytes: int | None = None,
    ) -> LocalUploadStagingSession:
        """Acquire an exclusive sentinel lock and open an isolated `.tmp` payload file."""
        effective_max = self._max_upload_bytes if max_bytes is None else max_bytes
        if isinstance(effective_max, bool) or effective_max <= 0:
            raise ValueError("max_bytes must be a positive integer.")

        resolved_id = upload_id if upload_id is not None else uuid.uuid4()
        if not isinstance(resolved_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")

        ensure_safe_root_directory(self._temp_dir, label="TEMP_STORAGE_DIR")
        payload_path = safe_resolve_under_root(
            self._temp_dir,
            self._payload_relative_key(resolved_id),
            root_label="TEMP_STORAGE_DIR",
        )
        lock = acquire_upload_sentinel_lock(self._temp_dir, self._lock_relative_key(resolved_id))

        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY

        try:
            payload_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(payload_path, flags, 0o600)
        except FileExistsError as exc:
            lock.release()
            raise UploadLockError(
                "Duplicate upload identifier already has a staged payload.",
                error_code="DUPLICATE_UPLOAD_ID",
            ) from exc
        except OSError as exc:
            lock.release()
            raise StorageIOError("Unable to initialize temporary upload file.") from exc

        return LocalUploadStagingSession(
            upload_id=resolved_id,
            lock=lock,
            payload_path=payload_path,
            payload_fd=fd,
            max_bytes=effective_max,
        )

    def read_metadata(self, upload_id: uuid.UUID) -> StagedUploadMetadata:
        """Inspect an existing staged `.tmp` payload and compute size, SHA-256, and header."""
        if not isinstance(upload_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")

        payload_path = safe_resolve_under_root(
            self._temp_dir,
            self._payload_relative_key(upload_id),
            root_label="TEMP_STORAGE_DIR",
        )
        if not os.path.lexists(payload_path):
            raise InvalidUploadError("Staged upload payload does not exist.")
        assert_regular_file_not_symlink(payload_path)

        hasher = hashlib.sha256()
        total = 0
        header = bytearray()
        try:
            with payload_path.open("rb") as handle:
                while chunk := handle.read(DEFAULT_STREAM_CHUNK_BYTES):
                    if len(header) < len(PDF_MAGIC_HEADER):
                        needed = len(PDF_MAGIC_HEADER) - len(header)
                        header.extend(chunk[:needed])
                    hasher.update(chunk)
                    total += len(chunk)
        except OSError as exc:
            raise StorageIOError("Unable to read staged upload payload.") from exc

        return StagedUploadMetadata(
            upload_id=upload_id,
            size_bytes=total,
            sha256=hasher.hexdigest(),
            finalized=True,
            has_pdf_header=bytes(header[: len(PDF_MAGIC_HEADER)]) == PDF_MAGIC_HEADER,
            payload_exists=True,
        )

    def cleanup_uncontended_payload(self, upload_id: uuid.UUID) -> bool:
        """Acquire exclusive lock first, then delete `.tmp` without unlinking `.lock`."""
        if not isinstance(upload_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")

        ensure_safe_root_directory(self._temp_dir, label="TEMP_STORAGE_DIR")
        payload_path = safe_resolve_under_root(
            self._temp_dir,
            self._payload_relative_key(upload_id),
            root_label="TEMP_STORAGE_DIR",
        )
        lock = acquire_upload_sentinel_lock(self._temp_dir, self._lock_relative_key(upload_id))
        try:
            return _unlink_if_regular_file(payload_path)
        finally:
            lock.release()

    def try_acquire_lock(self, upload_id: uuid.UUID) -> SentinelFileLock | None:
        """Attempt non-blocking upload sentinel acquisition; return None if contended."""
        if not isinstance(upload_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")
        ensure_safe_root_directory(self._temp_dir, label="TEMP_STORAGE_DIR")
        return try_acquire_upload_sentinel_lock(self._temp_dir, self._lock_relative_key(upload_id))

    def probe_lock_read_only(self, upload_id: uuid.UUID) -> DryRunLockStatus:
        """Inspect upload lock status without creating sentinel files or directories."""
        if not isinstance(upload_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")
        return probe_upload_sentinel_lock_read_only(
            self._temp_dir,
            self._lock_relative_key(upload_id),
        )

    def try_cleanup_uncontended_payload(
        self,
        upload_id: uuid.UUID,
        *,
        upload_lock: SentinelFileLock | None = None,
    ) -> bool | None:
        """Attempt non-blocking upload cleanup; return None if `.lock` is currently held."""
        if not isinstance(upload_id, uuid.UUID):
            raise ValueError("upload_id must be a uuid.UUID.")

        ensure_safe_root_directory(self._temp_dir, label="TEMP_STORAGE_DIR")
        payload_path = safe_resolve_under_root(
            self._temp_dir,
            self._payload_relative_key(upload_id),
            root_label="TEMP_STORAGE_DIR",
        )
        if upload_lock is not None:
            expected_lock = safe_resolve_under_root(
                self._temp_dir,
                self._lock_relative_key(upload_id),
                root_label="TEMP_STORAGE_DIR",
            )
            if not upload_lock.is_locked or upload_lock.sentinel_path != expected_lock:
                raise UploadLockError("Provided upload lock does not match target upload_id.")
            return _unlink_if_regular_file(payload_path)

        lock = try_acquire_upload_sentinel_lock(self._temp_dir, self._lock_relative_key(upload_id))
        if lock is None:
            return None
        try:
            return _unlink_if_regular_file(payload_path)
        finally:
            lock.release()

    def list_staged_payload_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing regular `.tmp` upload payloads as `(upload_id, mtime_epoch)`."""
        uploads_dir = self._temp_dir / "uploads"
        if not os.path.lexists(uploads_dir) or uploads_dir.is_symlink() or not uploads_dir.is_dir():
            return []

        entries: list[tuple[uuid.UUID, float]] = []
        try:
            with os.scandir(uploads_dir) as it:
                for entry in it:
                    if not entry.name.endswith(".tmp") or entry.is_symlink():
                        continue
                    stem = entry.name[:-4]
                    upload_id = parse_canonical_uuid(stem)
                    if upload_id is None or not entry.is_file(follow_symlinks=False):
                        continue
                    stat_result = entry.stat(follow_symlinks=False)
                    entries.append((upload_id, stat_result.st_mtime))
        except OSError as exc:
            raise StorageIOError("Unable to scan staged upload directory.") from exc
        entries.sort(key=lambda item: (item[1], str(item[0])))
        return entries

    def scan_staged_payload_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
    ) -> BoundedUploadScanResult:
        """Incrementally examine up to `limit` `.tmp` files and at most `entry_budget` entries."""
        return scan_uuid_tmp_batch(
            self._temp_dir / "uploads",
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
        )
