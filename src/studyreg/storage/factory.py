"""Dependency-injected factory for creating LocalDocumentStorage from Settings."""

from __future__ import annotations

from studyreg.config import Settings, get_settings
from studyreg.storage.exceptions import StorageConfigurationError
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.schemas import DEFAULT_MAX_UPLOAD_BYTES


def create_document_storage(
    settings: Settings | None = None,
    *,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
) -> LocalDocumentStorage:
    """Construct a LocalDocumentStorage instance from centralized Settings."""
    cfg = settings if settings is not None else get_settings()
    if not isinstance(cfg, Settings):
        raise StorageConfigurationError("settings must be an instance of Settings.")
    return LocalDocumentStorage(
        data_dir=cfg.DATA_DIR,
        document_storage_dir=cfg.DOCUMENT_STORAGE_DIR,
        temp_storage_dir=cfg.TEMP_STORAGE_DIR,
        max_upload_bytes=max_upload_bytes,
    )
