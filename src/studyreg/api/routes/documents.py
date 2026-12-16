"""Protected PDF document upload endpoint delegating to UploadOrchestrationService."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from fastapi.responses import JSONResponse

from studyreg.api.dependencies import (
    extract_request_id,
    get_current_human_principal,
    get_upload_orchestration_service,
)
from studyreg.models import DocumentType
from studyreg.schemas import DocumentUploadResponse
from studyreg.security import AuthenticationError, AuthorizationError, HumanPrincipal
from studyreg.services import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    RegistrationIntegrityError,
    ServiceError,
    UploadOrchestrationError,
    UploadOrchestrationService,
)
from studyreg.storage import InvalidUploadError, StorageError, StorageIOError, UploadSizeLimitError

UPLOAD_CHUNK_SIZE = 64 * 1024

router = APIRouter(
    prefix="/api/v1/admin/documents",
    tags=["documents"],
)


def _iter_upload_chunks(upload_file: UploadFile) -> Iterator[bytes]:
    """Yield fixed-size binary chunks lazily from the streamed upload file."""
    while True:
        chunk = upload_file.file.read(UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        yield chunk


def map_upload_error_to_response(
    exc: AuthenticationError | AuthorizationError | ServiceError | StorageError,
) -> JSONResponse:
    """Translate upload auth, authorization, service, and storage exceptions safely."""
    if isinstance(exc, AuthenticationError):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "detail": "Missing or invalid authentication credentials.",
                "error_code": exc.error_code,
            },
            headers={"WWW-Authenticate": "Bearer"},
        )
    if isinstance(exc, AuthorizationError):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": "Forbidden.", "error_code": exc.error_code},
        )
    if isinstance(exc, EntityNotFoundError):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Target regulation version was not found.",
                "error_code": "REGULATION_VERSION_NOT_FOUND",
            },
        )
    if isinstance(exc, DuplicateRegistrationError):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "Document already exists for this regulation version.",
                "error_code": "DUPLICATE_DOCUMENT",
            },
        )
    if isinstance(exc, UploadSizeLimitError):
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={
                "detail": "Uploaded PDF exceeds the maximum allowed upload size.",
                "error_code": "UPLOAD_SIZE_LIMIT_EXCEEDED",
            },
        )
    if isinstance(exc, InvalidUploadError):
        return JSONResponse(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            content={
                "detail": "Uploaded payload is not a valid PDF document.",
                "error_code": "UNSUPPORTED_MEDIA_TYPE",
            },
        )
    if isinstance(exc, RegistrationIntegrityError):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": "Invalid document upload metadata.",
                "error_code": "INVALID_UPLOAD_METADATA",
            },
        )
    if isinstance(exc, AmbiguousRegistrationError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": "Document upload registration outcome is pending reconciliation.",
                "error_code": "AMBIGUOUS_COMMIT_OUTCOME",
            },
        )
    if isinstance(exc, (UploadOrchestrationError, StorageIOError)):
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
            "detail": "Document upload failed.",
            "error_code": "DOCUMENT_UPLOAD_FAILED",
        },
    )


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload and register an official regulation PDF document",
)
def upload_document(
    request: Request,
    file: Annotated[UploadFile, File(description="Official regulation PDF document.")],
    regulation_version_id: Annotated[uuid.UUID, Form()],
    language: Annotated[Literal["de", "en"], Form()],
    document_type: Annotated[DocumentType, Form()],
    orchestration_service: Annotated[
        UploadOrchestrationService, Depends(get_upload_orchestration_service)
    ],
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
) -> DocumentUploadResponse | JSONResponse:
    """Authenticate human uploader, stream PDF to orchestration, and return 202 metadata."""
    request_id = extract_request_id(request)
    try:
        result = orchestration_service.upload_and_register(
            regulation_version_id=regulation_version_id,
            language=language,
            document_type=document_type,
            original_filename=file.filename or "upload.pdf",
            chunks=_iter_upload_chunks(file),
            actor=principal,
            request_id=request_id,
        )
    except (AuthenticationError, AuthorizationError, ServiceError, StorageError) as exc:
        return map_upload_error_to_response(exc)
    finally:
        file.file.close()

    return DocumentUploadResponse(
        document_id=result.source_document_id,
        ingestion_job_id=result.ingestion_job_id,
        sha256_checksum=result.sha256_checksum,
        processing_status="pending",
    )
