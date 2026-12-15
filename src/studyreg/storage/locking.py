"""Cross-platform (Windows & POSIX) exclusive non-blocking lock-file helper.

Locks are acquired on stable zero-byte `.lock` sentinel files inside staging.
Sentinels are intentionally NOT unlinked immediately upon release to prevent POSIX
inode races (where two processes open different inodes for the same lock path)
and Windows handle-sharing conflicts while deleting `.tmp` payload files.
"""

from __future__ import annotations

import os
from pathlib import Path

from studyreg.storage.exceptions import UploadLockError
from studyreg.storage.paths import assert_regular_file_not_symlink, safe_resolve_under_root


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


def acquire_upload_sentinel_lock(staging_root: Path, lock_relative_key: str) -> SentinelFileLock:
    """Resolve a sentinel path safely under `staging_root` and acquire an exclusive lock."""
    sentinel_path = safe_resolve_under_root(
        staging_root,
        lock_relative_key,
        root_label="TEMP_STORAGE_DIR",
    )
    lock = SentinelFileLock(sentinel_path)
    lock.acquire()
    return lock
