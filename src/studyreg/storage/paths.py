"""Safe path resolution and symlink-escape protection inside configured storage roots."""

from __future__ import annotations

import os
import stat
import uuid
from pathlib import Path

from studyreg.models.validators import validate_storage_key
from studyreg.storage.exceptions import StorageConfigurationError, StorageIOError, StoragePathError


def ensure_safe_root_directory(root_dir: Path, *, label: str) -> Path:
    """Ensure a configured root directory exists safely without symlink escapes."""
    if not isinstance(root_dir, Path):
        raise StorageConfigurationError(f"{label} must be a filesystem path.")

    if root_dir.is_symlink():
        raise StoragePathError(f"Configured {label} must not be a symbolic link.")

    try:
        root_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StorageConfigurationError(
            f"Unable to initialize configured {label} directory."
        ) from exc

    if root_dir.is_symlink():
        raise StoragePathError(f"Configured {label} must not be a symbolic link.")
    if not root_dir.is_dir():
        raise StorageConfigurationError(f"Configured {label} is not a directory.")

    return root_dir.resolve()


def _reject_symlink_component(path: Path) -> None:
    """Reject any path component (including dangling symlinks) that is a symbolic link."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StoragePathError("Unable to inspect storage path component.") from exc

    if stat.S_ISLNK(st.st_mode):
        raise StoragePathError("Symbolic links are forbidden inside storage roots.")


def validate_relative_storage_key(storage_key: str) -> str:
    """Validate a server-generated relative storage key strictly."""
    try:
        validated = validate_storage_key(storage_key)
    except ValueError as exc:
        raise StoragePathError(str(exc), error_code="INVALID_STORAGE_KEY") from exc

    if ":" in validated:
        raise StoragePathError(
            "storage_key must not contain ':' characters.",
            error_code="INVALID_STORAGE_KEY",
        )
    return validated


def safe_resolve_under_root(
    root_dir: Path,
    relative_key: str,
    *,
    root_label: str = "storage root",
    allow_directory_components: bool = True,
) -> Path:
    """Resolve a validated relative key inside `root_dir`, blocking symlinks and escapes."""
    validated_key = validate_relative_storage_key(relative_key)
    resolved_root = ensure_safe_root_directory(root_dir, label=root_label)

    segments = validated_key.split("/")
    current = root_dir
    for idx, segment in enumerate(segments):
        is_leaf = idx == len(segments) - 1
        current = current / segment
        _reject_symlink_component(current)
        if not is_leaf and os.path.lexists(current):
            if not allow_directory_components or not current.is_dir():
                raise StoragePathError("Parent storage path component is invalid.")

    resolved_target = current.resolve(strict=False)
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise StoragePathError("Resolved target escapes configured storage root.")

    return resolved_target


def safe_resolve_existing_under_root(
    root_dir: Path,
    relative_key: str,
    *,
    root_label: str = "storage root",
) -> Path | None:
    """Resolve `relative_key` under `root_dir` without creating any directories."""
    validated_key = validate_relative_storage_key(relative_key)
    if not isinstance(root_dir, Path):
        raise StoragePathError(f"{root_label} must be a filesystem path.")
    if root_dir.is_symlink():
        raise StoragePathError(f"Configured {root_label} must not be a symbolic link.")
    if not os.path.lexists(root_dir):
        return None
    if not root_dir.is_dir():
        raise StoragePathError(f"Configured {root_label} is not a directory.")

    resolved_root = root_dir.resolve()
    segments = validated_key.split("/")
    current = root_dir
    for idx, segment in enumerate(segments):
        is_leaf = idx == len(segments) - 1
        current = current / segment
        _reject_symlink_component(current)
        if not os.path.lexists(current):
            return None
        if not is_leaf and not current.is_dir():
            raise StoragePathError("Parent storage path component is invalid.")

    resolved_target = current.resolve(strict=False)
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise StoragePathError("Resolved target escapes configured storage root.")

    return resolved_target


def assert_regular_file_not_symlink(path: Path) -> None:
    """Verify an existing path is a regular file and not a symbolic link or directory."""
    _reject_symlink_component(path)
    if not path.exists() or not path.is_file():
        raise StoragePathError("Target storage path is not a regular file.")


def validate_uuid_value(value: object, *, label: str) -> uuid.UUID:
    """Validate that `value` is strictly a UUID instance."""
    if not isinstance(value, uuid.UUID):
        raise StoragePathError(f"{label} must be a UUID.", error_code="INVALID_UUID")
    return value


def validate_page_number_value(page_number: object, *, max_page: int = 99999) -> int:
    """Validate 1-based page number cleanly without accepting booleans."""
    if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
        raise StoragePathError("page_number must be a positive integer.")
    if page_number > max_page:
        raise StoragePathError(f"page_number must not exceed {max_page}.")
    return page_number


def safe_remove_tree_under_root(
    root_dir: Path,
    relative_dir_key: str,
    *,
    root_label: str,
) -> bool:
    """Safely remove a contained directory tree without ever following or deleting symlinks."""
    target_dir = safe_resolve_under_root(
        root_dir,
        relative_dir_key,
        root_label=root_label,
    )
    if not os.path.lexists(target_dir):
        return False
    _reject_symlink_component(target_dir)
    if not target_dir.is_dir():
        raise StoragePathError("Target directory path is not a directory.")

    try:
        for current_root, dirs, files in os.walk(target_dir, topdown=False, followlinks=False):
            current_path = Path(current_root)
            for name in files:
                file_path = current_path / name
                _reject_symlink_component(file_path)
                file_path.unlink()
            for name in dirs:
                dir_path = current_path / name
                _reject_symlink_component(dir_path)
                dir_path.rmdir()
        target_dir.rmdir()
        return True
    except StoragePathError:
        raise
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StorageIOError(f"Failed to remove directory under {root_label}.") from exc


def parse_canonical_uuid(raw_name: str) -> uuid.UUID | None:
    """Parse a canonical lowercase hyphenated UUID string, or return None."""
    try:
        parsed = uuid.UUID(raw_name)
    except (ValueError, TypeError, AttributeError):
        return None
    if str(parsed) != raw_name:
        return None
    return parsed


def latest_subtree_mtime(target_dir: Path) -> float:
    """Compute the latest modification time inside `target_dir` without following symlinks."""
    latest = os.lstat(target_dir).st_mtime
    for current_root, dirs, files in os.walk(target_dir, followlinks=False):
        current_path = Path(current_root)
        for name in dirs:
            entry = current_path / name
            _reject_symlink_component(entry)
            latest = max(latest, os.lstat(entry).st_mtime)
        for name in files:
            entry = current_path / name
            _reject_symlink_component(entry)
            latest = max(latest, os.lstat(entry).st_mtime)
    return latest
