"""Protected study program catalogue endpoints scoped by authorization policy."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from studyreg.api.dependencies import (
    get_authorization_policy,
    get_current_human_principal,
    get_study_program_repository,
    map_authorization_error_to_response,
)
from studyreg.db import get_db_session
from studyreg.models import MembershipStatus, StudyProgram
from studyreg.repositories import StudyProgramRepository
from studyreg.schemas import ProgramListResponse, ProgramSummaryResponse
from studyreg.security import AuthorizationError, AuthorizationPolicy, HumanPrincipal

router = APIRouter(prefix="/api/v1/programs", tags=["programs"])


def _to_program_response(program: StudyProgram) -> ProgramSummaryResponse:
    return ProgramSummaryResponse(
        id=program.id,
        institution_id=program.institution_id,
        program_code=program.program_code,
        title=program.title,
        degree_type=program.degree_type,
        faculty=program.faculty,
        default_language=program.default_language,
        corpus_fingerprint=program.corpus_fingerprint,
        is_active=program.is_active,
        created_at=program.created_at,
        updated_at=program.updated_at,
    )


@router.get(
    "",
    response_model=ProgramListResponse,
    summary="List study programs visible to the authenticated user",
)
def list_visible_programs(
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    session: Annotated[Session, Depends(get_db_session)],
    program_repo: Annotated[StudyProgramRepository, Depends(get_study_program_repository)],
    institution_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProgramListResponse:
    """List active programs visible to the caller based on role and active memberships."""
    if principal.is_platform_admin:
        programs = program_repo.list_programs(
            session,
            institution_id=institution_id,
            active_only=True,
            limit=limit,
            offset=offset,
        )
    else:
        now_utc = datetime.now(UTC)
        member_program_ids = [
            grant.study_program_id
            for grant in principal.memberships
            if grant.status == MembershipStatus.ACTIVE
            and (grant.expires_at is None or grant.expires_at > now_utc)
        ]
        programs = program_repo.list_by_ids(
            session,
            member_program_ids,
            institution_id=institution_id,
            active_only=True,
            limit=limit,
            offset=offset,
        )

    return ProgramListResponse(
        items=[_to_program_response(program) for program in programs],
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{program_id}",
    response_model=ProgramSummaryResponse,
    summary="Return sanitized metadata for one authorized study program",
)
def get_program_detail(
    program_id: uuid.UUID,
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
    program_repo: Annotated[StudyProgramRepository, Depends(get_study_program_repository)],
) -> ProgramSummaryResponse | JSONResponse:
    """Return program details if caller is authorized and program exists."""
    try:
        policy.require_program_access(
            principal,
            study_program_id=program_id,
            allow_public_only=False,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    program = program_repo.get_by_id(session, program_id)
    if program is None or (not program.is_active and not principal.is_platform_admin):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )
    return _to_program_response(program)
