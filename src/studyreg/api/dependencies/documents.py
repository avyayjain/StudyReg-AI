"""Application-scoped dependency wiring for document storage and upload orchestration."""

from __future__ import annotations

import logging
import threading
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from studyreg.api.dependencies.admin import get_request_settings
from studyreg.config import Settings
from studyreg.services import UploadOrchestrationService
from studyreg.storage import DocumentStorage, StorageError, create_document_storage

logger = logging.getLogger("studyreg.api.dependencies.documents")

_storage_init_lock = threading.Lock()


def get_document_storage(
    request: Request,
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> DocumentStorage:
    """Lazily initialize, validate, and cache app-scoped DocumentStorage on app.state."""
    cached = getattr(request.app.state, "document_storage", None)
    if cached is not None:
        return cached

    with _storage_init_lock:
        cached = getattr(request.app.state, "document_storage", None)
        if cached is None:
            try:
                storage = create_document_storage(settings)
                storage.ensure_storage_roots()
            except StorageError as exc:
                logger.error(
                    "Document storage initialization failed (error_code=%s).",
                    exc.error_code,
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Document storage is unavailable.",
                ) from None
            request.app.state.document_storage = storage
            cached = storage
    return cached


def get_upload_orchestration_service(
    request: Request,
    storage: Annotated[DocumentStorage, Depends(get_document_storage)],
) -> UploadOrchestrationService:
    """Build UploadOrchestrationService from app-scoped storage and runtime session factory."""
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        logger.error("Database session factory is not initialized on application state.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session factory is unavailable.",
        )
    return UploadOrchestrationService(
        storage=storage,
        session_factory=session_factory,
    )
