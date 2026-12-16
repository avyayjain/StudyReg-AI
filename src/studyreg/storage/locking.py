"""Cross-platform (Windows & POSIX) exclusive non-blocking lock-file helper.

Locks are acquired on stable zero-byte `.lock` sentinel files inside staging.
Sentinels are intentionally NOT unlinked immediately upon release to prevent POSIX
inode races (where two processes open different inodes for the same lock path)
and Windows handle-sharing conflicts while deleting `.tmp` payload files.
"""

from __future__ import annotations

import os
import uuid
from enum import StrEnum
from pathlib import Path

from studyreg.storage.exceptions import StorageIOError, StoragePathError, UploadLockError
from studyreg.storage.paths import (
    assert_regular_file_not_symlink,
    safe_resolve_existing_under_root,
    safe_resolve_under_root,
)


def _acquire_os_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_os_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class SentinelFileLock:
    """Exclusive non-blocking OS lock backed by a stable `.lock` sentinel file."""

    def __init__(self, sentinel_path: Path) -> None:
        self._sentinel_path = sentinel_path
        self._fd: int | None = None

    @property
    def is_locked(self) -> bool:
        return self._fd is not None

    @property
    def sentinel_path(self) -> Path:
        return self._sentinel_path

    def acquire(self) -> None:
        """Acquire an exclusive non-blocking lock or fail safely with UploadLockError."""
        if self._fd is not None:
            raise UploadLockError("Lock handle is already held.")

        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY

        fd: int | None = None
        try:
            # Verify sentinel path does not traverse a symlink before opening.
            if self._sentinel_path.is_symlink():
                raise UploadLockError("Lock sentinel path cannot be a symbolic link.")
            self._sentinel_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._sentinel_path, flags, 0o600)
            assert_regular_file_not_symlink(self._sentinel_path)
            _acquire_os_lock(fd)
            self._fd = fd
            fd = None
        except UploadLockError:
            raise
        except OSError as exc:
            raise UploadLockError(
                "Unable to acquire exclusive upload lock.",
                error_code="UPLOAD_LOCK_CONFLICT",
            ) from exc
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def release(self) -> None:
        """Release the OS lock and close the descriptor without unlinking the sentinel."""
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            _release_os_lock(fd)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> SentinelFileLock:
        if self._fd is None:
            self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


def acquire_sentinel_lock(
    staging_root: Path,
    lock_relative_key: str,
    *,
    root_label: str = "TEMP_STORAGE_DIR",
) -> SentinelFileLock:
    """Resolve a sentinel path safely under `staging_root` and acquire an exclusive lock."""
    sentinel_path = safe_resolve_under_root(
        staging_root,
        lock_relative_key,
        root_label=root_label,
    )
    lock = SentinelFileLock(sentinel_path)
    lock.acquire()
    return lock


def acquire_upload_sentinel_lock(staging_root: Path, lock_relative_key: str) -> SentinelFileLock:
    """Resolve an upload sentinel path safely under `staging_root` and acquire an exclusive lock."""
    return acquire_sentinel_lock(staging_root, lock_relative_key, root_label="TEMP_STORAGE_DIR")


def try_acquire_upload_sentinel_lock(
    staging_root: Path,
    lock_relative_key: str,
) -> SentinelFileLock | None:
    """Attempt non-blocking acquisition of an upload sentinel lock; return None if contended."""
    try:
        return acquire_upload_sentinel_lock(staging_root, lock_relative_key)
    except (UploadLockError, StorageIOError):
        return None


def job_lock_relative_key(job_id: uuid.UUID) -> str:
    """Validate `job_id` and return the canonical relative sentinel lock path."""
    if not isinstance(job_id, uuid.UUID):
        raise StoragePathError("job_id must be a UUID.", error_code="INVALID_JOB_ID")
    return f"jobs/{job_id}.lock"


def acquire_job_sentinel_lock(temp_storage_dir: Path, job_id: uuid.UUID) -> SentinelFileLock:
    """Acquire an exclusive non-blocking per-job lock at `TEMP_STORAGE_DIR/jobs/{job_id}.lock`."""
    return acquire_sentinel_lock(
        temp_storage_dir,
        job_lock_relative_key(job_id),
        root_label="TEMP_STORAGE_DIR",
    )


def try_acquire_job_sentinel_lock(
    temp_storage_dir: Path,
    job_id: uuid.UUID,
) -> SentinelFileLock | None:
    """Attempt non-blocking acquisition of `jobs/{job_id}.lock`; return None if contended."""
    try:
        return acquire_job_sentinel_lock(temp_storage_dir, job_id)
    except (UploadLockError, StorageIOError):
        return None


class DryRunLockStatus(StrEnum):
    """Non-mutating lock status observed without creating sentinel files or directories."""

    UNCONTENDED_EXISTING = "uncontended_existing"
    CONTENDED = "contended"
    UNVERIFIED_MISSING = "unverified_missing"


def probe_sentinel_lock_read_only(
    staging_root: Path,
    lock_relative_key: str,
    *,
    root_label: str = "TEMP_STORAGE_DIR",
) -> DryRunLockStatus:
    """Inspect whether an existing sentinel is contended without calling `O_CREAT` or `mkdir`."""
    sentinel_path = safe_resolve_existing_under_root(
        staging_root,
        lock_relative_key,
        root_label=root_label,
    )
    if sentinel_path is None or not os.path.lexists(sentinel_path):
        return DryRunLockStatus.UNVERIFIED_MISSING

    assert_regular_file_not_symlink(sentinel_path)
    flags = os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY

    fd: int | None = None
    try:
        fd = os.open(sentinel_path, flags)
        _acquire_os_lock(fd)
        _release_os_lock(fd)
        return DryRunLockStatus.UNCONTENDED_EXISTING
    except OSError:
        return DryRunLockStatus.CONTENDED
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def probe_job_sentinel_lock_read_only(
    temp_storage_dir: Path,
    job_id: uuid.UUID,
) -> DryRunLockStatus:
    """Non-mutating dry-run probe for `TEMP_STORAGE_DIR/jobs/{job_id}.lock`."""
    return probe_sentinel_lock_read_only(
        temp_storage_dir,
        job_lock_relative_key(job_id),
        root_label="TEMP_STORAGE_DIR",
    )


def probe_upload_sentinel_lock_read_only(
    temp_storage_dir: Path,
    lock_relative_key: str,
) -> DryRunLockStatus:
    """Non-mutating dry-run probe for `TEMP_STORAGE_DIR/uploads/{upload_id}.lock`."""
    return probe_sentinel_lock_read_only(
        temp_storage_dir,
        lock_relative_key,
        root_label="TEMP_STORAGE_DIR",
    )


def verify_held_job_lock(
    temp_storage_dir: Path,
    job_id: uuid.UUID,
    job_lock: object,
) -> None:
    """Verify caller holds an active `SentinelFileLock` matching `jobs/{job_id}.lock`."""
    expected_path = safe_resolve_under_root(
        temp_storage_dir,
        job_lock_relative_key(job_id),
        root_label="TEMP_STORAGE_DIR",
    )
    if not isinstance(job_lock, SentinelFileLock) or not job_lock.is_locked:
        raise UploadLockError(
            "An active per-job SentinelFileLock is required for job storage operations.",
            error_code="JOB_LOCK_REQUIRED",
        )
    if job_lock.sentinel_path != expected_path:
        raise UploadLockError(
            "Provided SentinelFileLock does not match the target job_id.",
            error_code="JOB_LOCK_MISMATCH",
        )
