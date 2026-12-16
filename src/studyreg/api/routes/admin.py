"""Platform Administrator routes for institutions, programs, memberships, and audit logs."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from studyreg.api.dependencies import (
    extract_request_id,
    get_institution_repository,
    get_membership_admin_service,
    get_program_admin_service,
    get_security_audit_service,
    get_study_program_repository,
    map_authorization_error_to_response,
    map_service_error_to_response,
    require_platform_admin,
)
from studyreg.db import get_db_session
from studyreg.models import AuditActorType, AuditOutcome, MembershipStatus, ProgramMembershipRole
from studyreg.repositories import InstitutionRepository, StudyProgramRepository
from studyreg.schemas import (
    CreateProgramRequest,
    GrantMembershipRequest,
    InstitutionListResponse,
    InstitutionSummaryResponse,
    MembershipListResponse,
    MembershipResponse,
    PatchMembershipRequest,
    ProgramListResponse,
    ProgramSummaryResponse,
    SecurityAuditLogListResponse,
    SecurityAuditLogResponse,
)
from studyreg.security import AuthorizationError, HumanPrincipal
from studyreg.services import (
    AuditActorContext,
    MembershipAdministrationService,
    MembershipRecordSummary,
    ProgramAdminService,
    SecurityAuditService,
    ServiceError,
)
from studyreg.services.membership_administration import MEMBERSHIP_EXPIRY_UNSET

router = APIRouter(prefix="/api/v1/admin", tags=["administration"])


def _to_membership_response(summary: MembershipRecordSummary) -> MembershipResponse:
    return MembershipResponse(
        id=summary.id,
        user_id=summary.user_id,
        study_program_id=summary.study_program_id,
        institution_id=summary.institution_id,
        program_code=summary.program_code,
        program_title=summary.program_title,
        role=ProgramMembershipRole(summary.role),
        status=MembershipStatus(summary.status),
        granted_by_user_id=summary.granted_by_user_id,
        granted_at=summary.granted_at,
        expires_at=summary.expires_at,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
    )


@router.get(
    "/institutions",
    response_model=InstitutionListResponse,
    summary="List institutions (Platform Administrator only)",
)
def admin_list_institutions(
    _admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    institution_repo: Annotated[InstitutionRepository, Depends(get_institution_repository)],
    active_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InstitutionListResponse:
    """List configured institutions with pagination."""
    institutions = institution_repo.list_institutions(
        session,
        active_only=active_only,
        limit=limit,
        offset=offset,
    )
    return InstitutionListResponse(
        items=[
            InstitutionSummaryResponse(
                id=inst.id,
                name=inst.name,
                is_active=inst.is_active,
                corpus_fingerprint=inst.corpus_fingerprint,
                created_at=inst.created_at,
                updated_at=inst.updated_at,
            )
            for inst in institutions
        ],
        limit=limit,
        offset=offset,
    )


@router.get(
    "/programs",
    response_model=ProgramListResponse,
    summary="List study programs for administration (Platform Administrator only)",
)
def admin_list_programs(
    _admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    program_repo: Annotated[StudyProgramRepository, Depends(get_study_program_repository)],
    institution_id: uuid.UUID | None = None,
    active_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProgramListResponse:
    """List all study programs with optional institution and status filtering."""
    programs = program_repo.list_programs(
        session,
        institution_id=institution_id,
        active_only=active_only,
        limit=limit,
        offset=offset,
    )
    return ProgramListResponse(
        items=[
            ProgramSummaryResponse(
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
            for program in programs
        ],
        limit=limit,
        offset=offset,
    )


@router.post(
    "/programs",
    response_model=ProgramSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new study program (Platform Administrator only)",
)
def admin_create_program(
    request: Request,
    payload: CreateProgramRequest,
    admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    program_service: Annotated[ProgramAdminService, Depends(get_program_admin_service)],
    audit_service: Annotated[SecurityAuditService, Depends(get_security_audit_service)],
) -> ProgramSummaryResponse | JSONResponse:
    """Create a StudyProgram and persist an atomic security audit entry."""
    request_id = extract_request_id(request)
    try:
        created = program_service.create_program(
            session,
            institution_id=payload.institution_id,
            program_code=payload.program_code,
            title=payload.title,
            degree_type=payload.degree_type,
            faculty=payload.faculty,
            default_language=payload.default_language,
            is_active=payload.is_active,
        )
        audit_service.record_event(
            session,
            actor=AuditActorContext.from_human_principal(admin, request_id=request_id),
            action="program.created",
            resource_type="study_program",
            resource_id=created.id,
            institution_id=created.institution_id,
            study_program_id=created.id,
            outcome=AuditOutcome.SUCCEEDED,
            metadata={"program_code": created.program_code},
        )
        session.commit()
    except AuthorizationError as exc:
        session.rollback()
        return map_authorization_error_to_response(exc)
    except ServiceError as exc:
        session.rollback()
        return map_service_error_to_response(exc)

    return ProgramSummaryResponse(
        id=created.id,
        institution_id=created.institution_id,
        program_code=created.program_code,
        title=created.title,
        degree_type=created.degree_type,
        faculty=created.faculty,
        default_language=created.default_language,
        corpus_fingerprint=created.corpus_fingerprint,
        is_active=created.is_active,
        created_at=created.created_at,
        updated_at=created.updated_at,
    )


@router.get(
    "/users/{user_id}/memberships",
    response_model=MembershipListResponse,
    summary="List a user's study-program memberships (Platform Administrator only)",
)
def admin_list_user_memberships(
    user_id: uuid.UUID,
    admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    membership_service: Annotated[
        MembershipAdministrationService, Depends(get_membership_admin_service)
    ],
) -> MembershipListResponse | JSONResponse:
    """List all program memberships for `user_id`."""
    try:
        items = membership_service.list_user_memberships(
            session,
            actor=admin,
            target_user_id=user_id,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)
    except ServiceError as exc:
        return map_service_error_to_response(exc)

    return MembershipListResponse(
        user_id=user_id,
        items=[_to_membership_response(item) for item in items],
    )


@router.post(
    "/users/{user_id}/memberships",
    response_model=MembershipResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Grant a study-program membership to a user (Platform Administrator only)",
)
def admin_grant_membership(
    request: Request,
    user_id: uuid.UUID,
    payload: GrantMembershipRequest,
    admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    membership_service: Annotated[
        MembershipAdministrationService, Depends(get_membership_admin_service)
    ],
) -> MembershipResponse | JSONResponse:
    """Create a membership and atomic audit log in one transaction."""
    request_id = extract_request_id(request)
    try:
        created = membership_service.grant_membership(
            session,
            actor=admin,
            target_user_id=user_id,
            study_program_id=payload.study_program_id,
            role=payload.role,
            expires_at=payload.expires_at,
            reason_code=payload.reason_code,
            request_id=request_id,
        )
        session.commit()
    except AuthorizationError as exc:
        session.rollback()
        return map_authorization_error_to_response(exc)
    except ServiceError as exc:
        session.rollback()
        return map_service_error_to_response(exc)

    return _to_membership_response(created)


@router.patch(
    "/users/{user_id}/memberships/{membership_id}",
    response_model=MembershipResponse,
    summary="Update membership role, status, or expiry (Platform Administrator only)",
)
def admin_patch_membership(
    request: Request,
    user_id: uuid.UUID,
    membership_id: uuid.UUID,
    payload: PatchMembershipRequest,
    admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    membership_service: Annotated[
        MembershipAdministrationService, Depends(get_membership_admin_service)
    ],
) -> MembershipResponse | JSONResponse:
    """Update a user's program membership atomically alongside audit log entries."""
    request_id = extract_request_id(request)
    expires_arg = (
        payload.expires_at if "expires_at" in payload.model_fields_set else MEMBERSHIP_EXPIRY_UNSET
    )
    try:
        updated = membership_service.apply_patch(
            session,
            actor=admin,
            target_user_id=user_id,
            membership_id=membership_id,
            role=payload.role,
            status=payload.status,
            expires_at=expires_arg,
            reason_code=payload.reason_code,
            request_id=request_id,
        )
        session.commit()
    except AuthorizationError as exc:
        session.rollback()
        return map_authorization_error_to_response(exc)
    except ServiceError as exc:
        session.rollback()
        return map_service_error_to_response(exc)

    return _to_membership_response(updated)


@router.get(
    "/audit-logs",
    response_model=SecurityAuditLogListResponse,
    summary="Query sanitized security audit logs (Platform Administrator only)",
)
def admin_list_audit_logs(
    _admin: Annotated[HumanPrincipal, Depends(require_platform_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    audit_service: Annotated[SecurityAuditService, Depends(get_security_audit_service)],
    action: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    outcome: AuditOutcome | None = None,
    actor_type: AuditActorType | None = None,
    actor_user_id: uuid.UUID | None = None,
    resource_type: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    resource_id: uuid.UUID | None = None,
    institution_id: uuid.UUID | None = None,
    study_program_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SecurityAuditLogListResponse | JSONResponse:
    """List append-only security audit records with deterministic ordering and pagination."""
    try:
        items = audit_service.list_logs(
            session,
            action=action,
            outcome=outcome,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            institution_id=institution_id,
            study_program_id=study_program_id,
            limit=limit,
            offset=offset,
        )
        total = audit_service.count_logs(
            session,
            action=action,
            outcome=outcome,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            institution_id=institution_id,
            study_program_id=study_program_id,
        )
    except ServiceError as exc:
        return map_service_error_to_response(exc)

    return SecurityAuditLogListResponse(
        items=[
            SecurityAuditLogResponse(
                id=entry.id,
                occurred_at=entry.occurred_at,
                actor_type=AuditActorType(entry.actor_type),
                actor_user_id=entry.actor_user_id,
                actor_identifier=entry.actor_identifier,
                action=entry.action,
                resource_type=entry.resource_type,
                resource_id=entry.resource_id,
                institution_id=entry.institution_id,
                study_program_id=entry.study_program_id,
                outcome=AuditOutcome(entry.outcome),
                request_id=entry.request_id,
                metadata=entry.audit_metadata or {},
            )
            for entry in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
