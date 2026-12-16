"""Job-scoped scratch directories under `TEMP_STORAGE_DIR/jobs/{job_id}/`."""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from studyreg.storage.exceptions import InvalidUploadError, StorageIOError, StoragePathError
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
    safe_resolve_under_root,
    validate_page_number_value,
    validate_relative_storage_key,
    validate_uuid_value,
)
from studyreg.storage.scanning import (
    BoundedScratchScanResult,
    ResumableDirCursor,
    scan_uuid_subdir_batch,
)
from studyreg.storage.schemas import (
    DEFAULT_MAX_UPLOAD_BYTES,
    MAX_GENERATION_PAGE_NUMBER,
    PNG_MAGIC_HEADER,
    StagedPreviewResult,
)


def job_scratch_relative_key(job_id: uuid.UUID) -> str:
    """Return validated relative scratch directory key for `job_id`."""
    validated = validate_uuid_value(job_id, label="job_id")
    return f"jobs/{validated}"


def job_ocr_scratch_relative_key(job_id: uuid.UUID, filename: str) -> str:
    """Validate and build relative path inside `jobs/{job_id}/ocr_scratch/`."""
    validated_job = validate_uuid_value(job_id, label="job_id")
    validated_name = validate_relative_storage_key(filename)
    return f"jobs/{validated_job}/ocr_scratch/{validated_name}"


def job_staged_preview_relative_key(job_id: uuid.UUID, page_number: int) -> str:
    """Validate and build staged PNG key `jobs/{job_id}/pages_staging/page_{p:04d}.png`."""
    validated_job = validate_uuid_value(job_id, label="job_id")
    page = validate_page_number_value(page_number, max_page=MAX_GENERATION_PAGE_NUMBER)
    return f"jobs/{validated_job}/pages_staging/page_{page:04d}.png"


def _write_exclusive_bytes(target_path: Path, data: bytes, *, error_context: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd: int | None = None
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target_path, flags, 0o600)
        view = memoryview(data)
        total = len(view)
        offset = 0
        while offset < total:
            offset += os.write(fd, view[offset:])
    except FileExistsError:
        raise
    except OSError as exc:
        raise StorageIOError(f"Failed to write {error_context}.") from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class JobScratchManager:
    """Manages isolated per-job OCR scratch and staged preview artifacts."""

    def __init__(self, temp_storage_dir: Path) -> None:
        self._temp_dir = temp_storage_dir

    def initialize_workspace(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock,
    ) -> str:
        """Create `TEMP_STORAGE_DIR/jobs/{job_id}/{ocr_scratch,pages_staging}` safely."""
        validated_id = validate_uuid_value(job_id, label="job_id")
        verify_held_job_lock(self._temp_dir, validated_id, job_lock)
        ensure_safe_root_directory(self._temp_dir, label="TEMP_STORAGE_DIR")

        base_rel = job_scratch_relative_key(validated_id)
        for sub in ("ocr_scratch", "pages_staging"):
            target = safe_resolve_under_root(
                self._temp_dir,
                f"{base_rel}/{sub}",
                root_label="TEMP_STORAGE_DIR",
            )
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageIOError("Unable to initialize job scratch directories.") from exc
            # Re-verify no symlink was introduced during mkdir.
            safe_resolve_under_root(
                self._temp_dir,
                f"{base_rel}/{sub}",
                root_label="TEMP_STORAGE_DIR",
            )
        return base_rel

    def write_ocr_scratch_file(
        self,
        job_id: uuid.UUID,
        relative_filename: str,
        data: bytes,
        *,
        job_lock: SentinelFileLock,
    ) -> str:
        """Write temporary OCR raster/preprocessed bytes inside `jobs/{job_id}/ocr_scratch/`."""
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            raise InvalidUploadError("OCR scratch payload must be non-empty bytes.")
        validated_id = validate_uuid_value(job_id, label="job_id")
        verify_held_job_lock(self._temp_dir, validated_id, job_lock)

        rel_key = job_ocr_scratch_relative_key(validated_id, relative_filename)
        target_path = safe_resolve_under_root(
            self._temp_dir,
            rel_key,
            root_label="TEMP_STORAGE_DIR",
        )
        try:
            _write_exclusive_bytes(target_path, bytes(data), error_context="OCR scratch file")
        except FileExistsError as exc:
            raise InvalidUploadError(
                "Target OCR scratch file already exists.",
                error_code="OCR_SCRATCH_EXISTS",
            ) from exc
        safe_resolve_under_root(self._temp_dir, rel_key, root_label="TEMP_STORAGE_DIR")
        return rel_key

    def remove_ocr_scratch_file(
        self,
        job_id: uuid.UUID,
        relative_filename: str,
        *,
        job_lock: SentinelFileLock,
    ) -> bool:
        """Delete a single per-page OCR scratch file while holding `job_lock`."""
        validated_id = validate_uuid_value(job_id, label="job_id")
        verify_held_job_lock(self._temp_dir, validated_id, job_lock)

        rel_key = job_ocr_scratch_relative_key(validated_id, relative_filename)
        target_path = safe_resolve_under_root(
            self._temp_dir,
            rel_key,
            root_label="TEMP_STORAGE_DIR",
        )
        if not os.path.lexists(target_path):
            return False
        assert_regular_file_not_symlink(target_path)
        try:
            target_path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StorageIOError("Failed to remove OCR scratch file.") from exc

    def stage_page_preview(
        self,
        job_id: uuid.UUID,
        page_number: int,
        data: bytes,
        *,
        job_lock: SentinelFileLock,
        require_png_header: bool = False,
    ) -> StagedPreviewResult:
        """Stage a 150 DPI preview PNG inside `jobs/{job_id}/pages_staging/` cleanly."""
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            raise InvalidUploadError("Staged preview payload must be non-empty bytes.")
        payload = bytes(data)
        if require_png_header and not payload.startswith(PNG_MAGIC_HEADER):
            raise InvalidUploadError(
                "Staged preview payload must start with a valid PNG header.",
                error_code="INVALID_PNG_HEADER",
            )

        validated_id = validate_uuid_value(job_id, label="job_id")
        page = validate_page_number_value(page_number, max_page=MAX_GENERATION_PAGE_NUMBER)
        verify_held_job_lock(self._temp_dir, validated_id, job_lock)

        rel_key = job_staged_preview_relative_key(validated_id, page)
        target_path = safe_resolve_under_root(
            self._temp_dir,
            rel_key,
            root_label="TEMP_STORAGE_DIR",
        )
        try:
            _write_exclusive_bytes(target_path, payload, error_context="staged page preview")
        except FileExistsError as exc:
            raise InvalidUploadError(
                "Staged preview for this page already exists in this job.",
                error_code="STAGED_PREVIEW_EXISTS",
            ) from exc

        safe_resolve_under_root(self._temp_dir, rel_key, root_label="TEMP_STORAGE_DIR")
        digest = hashlib.sha256(payload).hexdigest()
        return StagedPreviewResult(
            job_id=validated_id,
            page_number=page,
            staged_relative_key=rel_key,
            sha256=digest,
            size_bytes=len(payload),
        )

    def resolve_staged_preview_path(self, job_id: uuid.UUID, page_number: int) -> Path:
        """Resolve and symlink-check a staged page preview file inside `TEMP_STORAGE_DIR`."""
        rel_key = job_staged_preview_relative_key(job_id, page_number)
        target = safe_resolve_under_root(
            self._temp_dir,
            rel_key,
            root_label="TEMP_STORAGE_DIR",
        )
        assert_regular_file_not_symlink(target)
        return target

    def read_staged_preview(self, job_id: uuid.UUID, page_number: int) -> bytes:
        """Read staged preview bytes safely without following symlinks."""
        target = self.resolve_staged_preview_path(job_id, page_number)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise StorageIOError("Failed to read staged page preview.") from exc

    def workspace_exists(self, job_id: uuid.UUID) -> bool:
        """Return True if `TEMP_STORAGE_DIR/jobs/{job_id}/` exists cleanly as a directory."""
        rel_key = job_scratch_relative_key(job_id)
        try:
            target = safe_resolve_under_root(
                self._temp_dir,
                rel_key,
                root_label="TEMP_STORAGE_DIR",
            )
        except StoragePathError:
            raise
        return os.path.lexists(target) and not target.is_symlink() and target.is_dir()

    def cleanup_job_scratch(
        self,
        job_id: uuid.UUID,
        *,
        job_lock: SentinelFileLock | None = None,
    ) -> bool:
        """Safely delete `TEMP_STORAGE_DIR/jobs/{job_id}/` only under valid per-job lock."""
        validated_id = validate_uuid_value(job_id, label="job_id")
        rel_key = job_scratch_relative_key(validated_id)

        if job_lock is not None:
            verify_held_job_lock(self._temp_dir, validated_id, job_lock)
            return safe_remove_tree_under_root(
                self._temp_dir,
                rel_key,
                root_label="TEMP_STORAGE_DIR",
            )

        acquired = try_acquire_job_sentinel_lock(self._temp_dir, validated_id)
        if acquired is None:
            return False
        try:
            return safe_remove_tree_under_root(
                self._temp_dir,
                rel_key,
                root_label="TEMP_STORAGE_DIR",
            )
        finally:
            acquired.release()

    def list_job_scratch_entries(self) -> list[tuple[uuid.UUID, float]]:
        """List existing `jobs/{job_id}/` directories as `(job_id, latest_mtime_epoch)`."""
        jobs_dir = self._temp_dir / "jobs"
        if not os.path.lexists(jobs_dir) or jobs_dir.is_symlink() or not jobs_dir.is_dir():
            return []

        entries: list[tuple[uuid.UUID, float]] = []
        try:
            with os.scandir(jobs_dir) as it:
                for entry in it:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    job_id = parse_canonical_uuid(entry.name)
                    if job_id is None:
                        continue
                    mtime = latest_subtree_mtime(Path(entry.path))
                    entries.append((job_id, mtime))
        except StoragePathError:
            raise
        except OSError as exc:
            raise StorageIOError("Unable to scan job scratch directory.") from exc
        entries.sort(key=lambda item: (item[1], str(item[0])))
        return entries

    def scan_job_scratch_batch(
        self,
        *,
        cursor: ResumableDirCursor,
        limit: int,
        entry_budget: int | None = None,
        directory_open_budget: int | None = None,
    ) -> BoundedScratchScanResult:
        """Incrementally examine up to `limit` scratch dirs within entry and open budgets."""
        _ = DEFAULT_MAX_UPLOAD_BYTES
        return scan_uuid_subdir_batch(
            self._temp_dir / "jobs",
            cursor=cursor,
            limit=limit,
            entry_budget=entry_budget,
            directory_open_budget=directory_open_budget,
            error_context="job scratch directory",
        )
