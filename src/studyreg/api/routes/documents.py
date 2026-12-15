"""Protected administrative document upload endpoints."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.responses import JSONResponse

from studyreg.api.dependencies import get_upload_orchestration_service, require_admin
from studyreg.schemas.documents import DocumentUploadResponse
from studyreg.services import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
    UploadOrchestrationError,
    UploadOrchestrationService,
)
from studyreg.storage import (
    InvalidUploadError,
    StorageConfigurationError,
    StorageError,
    StorageIOError,
    UploadLockError,
    UploadSizeLimitError,
)

logger = logging.getLogger("studyreg.api.routes.documents")

UPLOAD_CHUNK_SIZE = 64 * 1024  # 64 KiB incremental reads from the uploaded stream

router = APIRouter(
    prefix="/api/v1/admin/documents",
    tags=["admin-documents"],
)


def _iter_upload_chunks(
    upload_file: UploadFile,
    *,
    chunk_size: int = UPLOAD_CHUNK_SIZE,
) -> Iterator[bytes]:
    """Yield fixed-size chunks lazily from UploadFile without loading whole payload."""
    while True:
        chunk = upload_file.file.read(chunk_size)
        if not chunk:
            break
        yield chunk


def _safe_close_upload(upload_file: UploadFile) -> None:
    """Close the underlying spooled file stream reliably without masking handler errors."""
    try:
        upload_file.file.close()
    except Exception as exc:
        logger.warning("Failed to close uploaded file stream (%s).", type(exc).__name__)


def map_upload_error_to_response(exc: ServiceError | StorageError) -> JSONResponse:
    """Translate known service/storage errors to fixed, non-leaky HTTP JSON responses."""
    if isinstance(exc, EntityNotFoundError):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Regulation version not found.",
                "error_code": "REGULATION_VERSION_NOT_FOUND",
            },
        )
    if isinstance(exc, DuplicateRegistrationError):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": (
                    "A document with this SHA-256 checksum already exists for the "
                    "specified regulation version."
                ),
                "error_code": "DUPLICATE_DOCUMENT",
            },
        )
    if isinstance(exc, UploadSizeLimitError):
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={
                "detail": "Uploaded file exceeds the configured maximum allowed size.",
                "error_code": "UPLOAD_SIZE_LIMIT_EXCEEDED",
            },
        )
    if isinstance(exc, InvalidUploadError):
        return JSONResponse(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            content={
                "detail": "Uploaded file is not a valid PDF document.",
                "error_code": "UNSUPPORTED_MEDIA_TYPE",
            },
        )
    if (
        isinstance(exc, RegistrationIntegrityError)
        and exc.error_code == "INVALID_ORIGINAL_FILENAME"
    ):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": "Invalid upload metadata.",
                "error_code": "INVALID_UPLOAD_METADATA",
            },
        )
    if isinstance(exc, AmbiguousRegistrationError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": (
                    "Document registration outcome could not be confirmed safely. "
                    "Please verify status before retrying."
                ),
                "error_code": "AMBIGUOUS_COMMIT_OUTCOME",
            },
        )
    if isinstance(
        exc,
        (
            UploadOrchestrationError,
            LeaseOwnershipError,
            InvalidStateTransitionError,
            StorageIOError,
            UploadLockError,
            StorageConfigurationError,
        ),
    ):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": "Document upload service is temporarily unavailable.",
                "error_code": "UPLOAD_SERVICE_UNAVAILABLE",
            },
        )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": "Document upload failed due to an internal processing error.",
            "error_code": "DOCUMENT_UPLOAD_FAILED",
        },
    )


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
    summary="Upload and register an official regulation PDF",
)
def upload_document(
    file: Annotated[UploadFile, File(...)],
    regulation_version_id: Annotated[uuid.UUID, Form(...)],
    language: Annotated[Literal["de", "en"], Form(...)],
    document_type: Annotated[
        Literal["original", "translation", "appendix", "supplementary"],
        Form(...),
    ],
    orchestration_service: Annotated[
        UploadOrchestrationService,
        Depends(get_upload_orchestration_service),
    ],
) -> DocumentUploadResponse | JSONResponse:
    """Accept an authenticated PDF upload, stream to orchestration, and return 202 Accepted."""
    try:
        result = orchestration_service.upload_and_register(
            regulation_version_id=regulation_version_id,
            language=language,
            document_type=document_type,
            original_filename=file.filename or "",
            chunks=_iter_upload_chunks(file),
        )
        if result.ingestion_job_id is None:
            raise AmbiguousRegistrationError(
                "Registered document is missing an associated ingestion job.",
            )
    except (ServiceError, StorageError) as exc:
        logger.warning(
            "Admin document upload failed (exc_type=%s, error_code=%s).",
            type(exc).__name__,
            exc.error_code,
        )
        return map_upload_error_to_response(exc)
    finally:
        _safe_close_upload(file)

    return DocumentUploadResponse(
        document_id=result.source_document_id,
        ingestion_job_id=result.ingestion_job_id,
        sha256_checksum=result.sha256_checksum,
        processing_status="pending",
    )
