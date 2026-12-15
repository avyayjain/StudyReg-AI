"""Safe path resolution and symlink-escape protection inside configured storage roots."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from studyreg.models.validators import validate_storage_key
from studyreg.storage.exceptions import StorageConfigurationError, StoragePathError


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


def assert_regular_file_not_symlink(path: Path) -> None:
    """Verify an existing path is a regular file and not a symbolic link or directory."""
    _reject_symlink_component(path)
    if not path.exists() or not path.is_file():
        raise StoragePathError("Target storage path is not a regular file.")
