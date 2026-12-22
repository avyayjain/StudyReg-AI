"""Program-scoped regulation catalog and source-document processing status APIs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.api.dependencies import (
    get_authorization_policy,
    get_current_human_principal,
    get_program_admin_service,
    map_authorization_error_to_response,
    map_service_error_to_response,
)
from studyreg.db import get_db_session
from studyreg.models import (
    IngestionJob,
    Institution,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.schemas import (
    DocumentProcessingStatusResponse,
    IngestionJobStatusResponse,
    RegulationCatalogItemResponse,
    RegulationCatalogResponse,
)
from studyreg.security import AuthorizationError, AuthorizationPolicy, HumanPrincipal
from studyreg.services import ProgramAdminService, ServiceError

router = APIRouter(prefix="/api/v1/programs", tags=["program-catalog"])


@router.get(
    "/{program_id}/regulations",
    response_model=RegulationCatalogResponse,
    summary="List currently retrievable regulations visible in a study program",
)
def list_program_regulations(
    program_id: uuid.UUID,
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
    program_service: Annotated[ProgramAdminService, Depends(get_program_admin_service)],
) -> RegulationCatalogResponse | JSONResponse:
    """Return only current, retrievable, applicable, and visibility-authorized regulations."""
    try:
        policy.require_program_access(
            principal,
            study_program_id=program_id,
            allow_public_only=False,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    as_of_date = datetime.now(UTC).date()
    permitted = tuple(
        visibility.value
        for visibility in policy.permitted_visibilities_for_program(
            principal,
            study_program_id=program_id,
        )
    )
    try:
        regulations = program_service.list_online_retrievable_regulations(
            session,
            study_program_id=program_id,
            as_of_date=as_of_date,
            visibility_levels=permitted,
        )
    except ServiceError as exc:
        return map_service_error_to_response(exc)

    visible_regulations = [
        RegulationCatalogItemResponse(
            id=regulation.id,
            title=regulation.title,
            regulation_code=regulation.regulation_code,
            description=regulation.description,
            applicability_scope=regulation.applicability_scope,
            created_at=regulation.created_at,
            updated_at=regulation.updated_at,
        )
        for regulation in regulations
    ]
    return RegulationCatalogResponse(
        study_program_id=program_id,
        as_of_date=as_of_date,
        total=len(visible_regulations),
        items=visible_regulations,
    )


@router.get(
    "/{program_id}/documents/{document_id}/status",
    response_model=DocumentProcessingStatusResponse,
    summary="Get authorized processing status for a source document",
)
def get_program_document_status(
    program_id: uuid.UUID,
    document_id: uuid.UUID,
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
) -> DocumentProcessingStatusResponse | JSONResponse:
    """Return safe lifecycle metadata only after program, applicability, and visibility checks."""
    try:
        policy.require_program_access(
            principal,
            study_program_id=program_id,
            allow_public_only=False,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    program = session.get(StudyProgram, program_id)
    if program is None or not program.is_active:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )
    institution = session.get(Institution, program.institution_id)
    if institution is None or not institution.is_active:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )

    document = session.get(SourceDocument, document_id)
    if document is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )
    version = session.get(RegulationVersion, document.regulation_version_id)
    if version is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )
    regulation = session.get(Regulation, version.regulation_id)
    if regulation is None or regulation.institution_id != program.institution_id:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )

    as_of_date = datetime.now(UTC).date()
    if regulation.applicability_scope != "institution_wide":
        link = session.scalar(
            select(ProgramRegulationApplicability).where(
                ProgramRegulationApplicability.study_program_id == program_id,
                ProgramRegulationApplicability.regulation_id == regulation.id,
                ProgramRegulationApplicability.institution_id == program.institution_id,
                ProgramRegulationApplicability.regulation_applicability_scope
                == regulation.applicability_scope,
            )
        )
        if (
            link is None
            or (link.effective_from is not None and link.effective_from > as_of_date)
            or (link.effective_to is not None and link.effective_to < as_of_date)
        ):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "detail": "Source document was not found.",
                    "error_code": "DOCUMENT_NOT_FOUND",
                },
            )

    try:
        policy.require_visibility_access(
            principal,
            study_program_id=program_id,
            visibility=regulation.visibility,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    latest_job = session.scalar(
        select(IngestionJob)
        .where(IngestionJob.source_document_id == document.id)
        .order_by(IngestionJob.attempt_number.desc())
        .limit(1)
    )
    job_response = (
        IngestionJobStatusResponse(
            id=latest_job.id,
            status=latest_job.status,
            job_type=latest_job.job_type,
            attempt_number=latest_job.attempt_number,
            started_at=latest_job.started_at,
            completed_at=latest_job.completed_at,
        )
        if latest_job is not None
        else None
    )
    return DocumentProcessingStatusResponse(
        document_id=document.id,
        study_program_id=program_id,
        regulation_id=regulation.id,
        regulation_version_id=version.id,
        language=document.language,
        document_type=document.document_type,
        processing_status=document.processing_status,
        page_count=document.page_count,
        created_at=document.created_at,
        updated_at=document.updated_at,
        latest_job=job_response,
    )
