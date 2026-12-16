"""Platform-administrator membership management service with mandatory audit logging."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from studyreg.models import (
    AuditOutcome,
    MembershipStatus,
    ProgramMembershipRole,
    StudyProgram,
    UserProgramMembership,
)
from studyreg.repositories import (
    DuplicateRecordError,
    InstitutionRepository,
    StudyProgramRepository,
    UserProgramMembershipRepository,
    UserRepository,
)
from studyreg.security import AuthorizationPolicy, HumanPrincipal
from studyreg.services.exceptions import (
    DuplicateMembershipError,
    InstitutionInactiveError,
    InvalidMembershipTransitionError,
    MembershipNotFoundError,
    MembershipValidationError,
    ProgramInactiveError,
    ProgramNotFoundError,
)
from studyreg.services.security_audit import AuditActorContext, SecurityAuditService

MEMBERSHIP_EXPIRY_UNSET = object()
_UNSET = MEMBERSHIP_EXPIRY_UNSET


def _normalize_role(role: ProgramMembershipRole | str) -> ProgramMembershipRole:
    if isinstance(role, ProgramMembershipRole):
        return role
    if not isinstance(role, str) or not role.strip():
        raise MembershipValidationError(
            "Unsupported program membership role.",
            error_code="INVALID_MEMBERSHIP_ROLE",
        )
    try:
        return ProgramMembershipRole(role.strip())
    except ValueError as exc:
        raise MembershipValidationError(
            "Unsupported program membership role; expected student, faculty, "
            "or program_coordinator.",
            error_code="INVALID_MEMBERSHIP_ROLE",
        ) from exc


def _normalize_status(target_status: MembershipStatus | str) -> MembershipStatus:
    if isinstance(target_status, MembershipStatus):
        return target_status
    if not isinstance(target_status, str) or not target_status.strip():
        raise MembershipValidationError(
            "Unsupported membership status.",
            error_code="INVALID_MEMBERSHIP_STATUS",
        )
    try:
        return MembershipStatus(target_status.strip())
    except ValueError as exc:
        raise MembershipValidationError(
            "Unsupported membership status.",
            error_code="INVALID_MEMBERSHIP_STATUS",
        ) from exc


def _normalize_future_utc_expiry(
    expires_at: datetime | None,
    *,
    now_utc: datetime,
) -> datetime | None:
    if expires_at is None:
        return None
    if (
        not isinstance(expires_at, datetime)
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
    ):
        raise MembershipValidationError(
            "expires_at must be a timezone-aware datetime.",
            error_code="INVALID_EXPIRES_AT",
        )
    normalized = expires_at.astimezone(UTC)
    if normalized <= now_utc:
        raise MembershipValidationError(
            "expires_at must be strictly in the future.",
            error_code="EXPIRES_AT_IN_PAST",
        )
    return normalized


@dataclass(frozen=True, slots=True)
class MembershipRecordSummary:
    """Safe internal summary for a UserProgramMembership and its target StudyProgram."""

    id: uuid.UUID
    user_id: uuid.UUID
    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    program_code: str
    program_title: str
    role: str
    status: str
    granted_by_user_id: uuid.UUID | None
    granted_at: datetime
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_models(
        cls,
        membership: UserProgramMembership,
        program: StudyProgram,
    ) -> MembershipRecordSummary:
        """Build summary from ORM entities without exposing User PII or external_subject."""
        return cls(
            id=membership.id,
            user_id=membership.user_id,
            study_program_id=membership.study_program_id,
            institution_id=program.institution_id,
            program_code=program.program_code,
            program_title=program.title,
            role=membership.role,
            status=membership.status,
            granted_by_user_id=membership.granted_by_user_id,
            granted_at=membership.granted_at,
            expires_at=membership.expires_at,
            created_at=membership.created_at,
            updated_at=membership.updated_at,
        )


class MembershipAdministrationService:
    """Manages program memberships exclusively for Platform Administrators with atomic audits.

    Every mutating operation writes both the membership change and its corresponding
    SecurityAuditLog record inside the caller-owned SQLAlchemy transaction and never calls
    `session.commit()` or `session.rollback()`.
    """

    def __init__(
        self,
        *,
        user_repo: UserRepository | None = None,
        program_repo: StudyProgramRepository | None = None,
        institution_repo: InstitutionRepository | None = None,
        membership_repo: UserProgramMembershipRepository | None = None,
        audit_service: SecurityAuditService | None = None,
        policy: AuthorizationPolicy | None = None,
    ) -> None:
        self._user_repo = user_repo or UserRepository()
        self._program_repo = program_repo or StudyProgramRepository()
        self._institution_repo = institution_repo or InstitutionRepository()
        self._membership_repo = membership_repo or UserProgramMembershipRepository()
        self._audit_service = audit_service or SecurityAuditService()
        self._policy = policy or AuthorizationPolicy()

    def _require_admin_actor(
        self,
        actor: HumanPrincipal,
        *,
        request_id: str | None = None,
    ) -> AuditActorContext:
        self._policy.require_platform_admin(actor)
        return AuditActorContext.from_human_principal(actor, request_id=request_id)

    def _load_owned_membership_locked(
        self,
        session: Session,
        *,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
    ) -> tuple[UserProgramMembership, StudyProgram]:
        target_user = self._user_repo.get_by_id(
            session,
            target_user_id,
            for_update=True,
            populate_existing=True,
        )
        if target_user is None:
            raise MembershipNotFoundError(
                "Target user was not found.",
                error_code="USER_NOT_FOUND",
            )

        membership = self._membership_repo.get_by_id(
            session,
            membership_id,
            for_update=True,
            populate_existing=True,
        )
        if membership is None or membership.user_id != target_user_id:
            raise MembershipNotFoundError("Program membership was not found.")

        program = self._program_repo.get_by_id(session, membership.study_program_id)
        if program is None:
            raise ProgramNotFoundError("Study program was not found.")
        return membership, program

    def list_user_memberships(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
    ) -> list[MembershipRecordSummary]:
        """List all memberships for `target_user_id` for a Platform Administrator."""
        self._policy.require_platform_admin(actor)
        target_user = self._user_repo.get_by_id(session, target_user_id)
        if target_user is None:
            raise MembershipNotFoundError(
                "Target user was not found.",
                error_code="USER_NOT_FOUND",
            )
        pairs = self._membership_repo.list_for_user(session, user_id=target_user_id)
        return [MembershipRecordSummary.from_models(m, p) for m, p in pairs]

    def grant_membership(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        study_program_id: uuid.UUID,
        role: ProgramMembershipRole | str,
        expires_at: datetime | None = None,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Create a new active program membership and atomic `membership.granted` audit log."""
        audit_actor = self._require_admin_actor(actor, request_id=request_id)
        normalized_role = _normalize_role(role)
        now_utc = datetime.now(UTC)
        normalized_expiry = _normalize_future_utc_expiry(expires_at, now_utc=now_utc)

        target_user = self._user_repo.get_by_id(
            session,
            target_user_id,
            for_update=True,
            populate_existing=True,
        )
        if target_user is None:
            raise MembershipNotFoundError(
                "Target user was not found.",
                error_code="USER_NOT_FOUND",
            )
        if not target_user.is_active:
            raise MembershipValidationError(
                "Cannot grant membership to an inactive user.",
                error_code="USER_INACTIVE",
            )

        program = self._program_repo.get_by_id(
            session,
            study_program_id,
            for_update=True,
            populate_existing=True,
        )
        if program is None:
            raise ProgramNotFoundError("Study program was not found.")
        if not program.is_active:
            raise ProgramInactiveError("Study program is inactive.")

        institution = self._institution_repo.get_by_id(session, program.institution_id)
        if institution is None or not institution.is_active:
            raise InstitutionInactiveError("Institution is inactive.")

        existing = self._membership_repo.get_membership(
            session,
            user_id=target_user_id,
            study_program_id=study_program_id,
            for_update=True,
            populate_existing=True,
        )
        if existing is not None:
            raise DuplicateMembershipError()

        membership = UserProgramMembership(
            user_id=target_user_id,
            study_program_id=study_program_id,
            role=normalized_role.value,
            status=MembershipStatus.ACTIVE.value,
            granted_by_user_id=actor.user_id,
            granted_at=now_utc,
            expires_at=normalized_expiry,
        )
        try:
            persisted = self._membership_repo.create(session, membership)
        except DuplicateRecordError as exc:
            raise DuplicateMembershipError() from exc

        metadata: dict[str, object] = {
            "target_user_id": target_user_id,
            "role": persisted.role,
            "status": persisted.status,
            "expires_at": persisted.expires_at,
        }
        if reason_code:
            metadata["reason_code"] = reason_code

        self._audit_service.record_event(
            session,
            actor=audit_actor,
            action="membership.granted",
            resource_type="user_program_membership",
            resource_id=persisted.id,
            institution_id=program.institution_id,
            study_program_id=program.id,
            outcome=AuditOutcome.SUCCEEDED,
            metadata=metadata,
        )
        return MembershipRecordSummary.from_models(persisted, program)

    def change_role(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        role: ProgramMembershipRole | str,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Change a non-revoked membership's role and record `membership.role_changed`."""
        audit_actor = self._require_admin_actor(actor, request_id=request_id)
        normalized_role = _normalize_role(role)
        membership, program = self._load_owned_membership_locked(
            session,
            target_user_id=target_user_id,
            membership_id=membership_id,
        )

        if membership.status == MembershipStatus.REVOKED.value:
            raise InvalidMembershipTransitionError(
                "Cannot change role of a revoked membership; reactivate it first.",
                error_code="CANNOT_MODIFY_REVOKED_MEMBERSHIP",
            )
        previous_role = membership.role
        if previous_role == normalized_role.value:
            return MembershipRecordSummary.from_models(membership, program)

        now_utc = datetime.now(UTC)
        if membership.expires_at is not None and membership.expires_at <= now_utc:
            raise InvalidMembershipTransitionError(
                "Cannot change role of an expired membership without extending or "
                "clearing expires_at.",
                error_code="MEMBERSHIP_EXPIRED",
            )

        membership.role = normalized_role.value
        membership.granted_by_user_id = actor.user_id
        membership.granted_at = now_utc
        updated = self._membership_repo.flush_changes(session, membership)

        metadata: dict[str, object] = {
            "target_user_id": target_user_id,
            "previous_role": previous_role,
            "new_role": updated.role,
            "status": updated.status,
        }
        if reason_code:
            metadata["reason_code"] = reason_code

        self._audit_service.record_event(
            session,
            actor=audit_actor,
            action="membership.role_changed",
            resource_type="user_program_membership",
            resource_id=updated.id,
            institution_id=program.institution_id,
            study_program_id=program.id,
            outcome=AuditOutcome.SUCCEEDED,
            metadata=metadata,
        )
        return MembershipRecordSummary.from_models(updated, program)

    def update_expiry(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        expires_at: datetime | None,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Update or clear `expires_at` on a non-revoked membership."""
        audit_actor = self._require_admin_actor(actor, request_id=request_id)
        now_utc = datetime.now(UTC)
        normalized_expiry = _normalize_future_utc_expiry(expires_at, now_utc=now_utc)
        membership, program = self._load_owned_membership_locked(
            session,
            target_user_id=target_user_id,
            membership_id=membership_id,
        )

        if membership.status == MembershipStatus.REVOKED.value:
            raise InvalidMembershipTransitionError(
                "Cannot change expiry of a revoked membership; reactivate it first.",
                error_code="CANNOT_MODIFY_REVOKED_MEMBERSHIP",
            )
        previous_expiry = membership.expires_at
        if previous_expiry == normalized_expiry:
            return MembershipRecordSummary.from_models(membership, program)

        membership.expires_at = normalized_expiry
        membership.granted_by_user_id = actor.user_id
        membership.granted_at = now_utc
        updated = self._membership_repo.flush_changes(session, membership)

        metadata: dict[str, object] = {
            "target_user_id": target_user_id,
            "previous_expires_at": previous_expiry,
            "new_expires_at": updated.expires_at,
        }
        if reason_code:
            metadata["reason_code"] = reason_code

        self._audit_service.record_event(
            session,
            actor=audit_actor,
            action="membership.expiry_changed",
            resource_type="user_program_membership",
            resource_id=updated.id,
            institution_id=program.institution_id,
            study_program_id=program.id,
            outcome=AuditOutcome.SUCCEEDED,
            metadata=metadata,
        )
        return MembershipRecordSummary.from_models(updated, program)

    def suspend_membership(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Transition an active membership to `suspended` and record `membership.suspended`."""
        return self._transition_status(
            session,
            actor=actor,
            target_user_id=target_user_id,
            membership_id=membership_id,
            target_status=MembershipStatus.SUSPENDED,
            reason_code=reason_code,
            request_id=request_id,
        )

    def revoke_membership(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Transition an active or suspended membership to `revoked` with `membership.revoked`."""
        return self._transition_status(
            session,
            actor=actor,
            target_user_id=target_user_id,
            membership_id=membership_id,
            target_status=MembershipStatus.REVOKED,
            reason_code=reason_code,
            request_id=request_id,
        )

    def reactivate_membership(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Transition a suspended or revoked membership back to `active`."""
        return self._transition_status(
            session,
            actor=actor,
            target_user_id=target_user_id,
            membership_id=membership_id,
            target_status=MembershipStatus.ACTIVE,
            reason_code=reason_code,
            request_id=request_id,
        )

    def _transition_status(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        target_status: MembershipStatus,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        audit_actor = self._require_admin_actor(actor, request_id=request_id)
        membership, program = self._load_owned_membership_locked(
            session,
            target_user_id=target_user_id,
            membership_id=membership_id,
        )
        previous_status = MembershipStatus(membership.status)

        if target_status == MembershipStatus.SUSPENDED:
            if previous_status != MembershipStatus.ACTIVE:
                raise InvalidMembershipTransitionError(
                    f"Cannot suspend membership in '{previous_status.value}' status."
                )
            action = "membership.suspended"
        elif target_status == MembershipStatus.REVOKED:
            if previous_status == MembershipStatus.REVOKED:
                raise InvalidMembershipTransitionError("Membership is already revoked.")
            action = "membership.revoked"
        elif target_status == MembershipStatus.ACTIVE:
            if previous_status == MembershipStatus.ACTIVE:
                raise InvalidMembershipTransitionError("Membership is already active.")
            target_user = self._user_repo.get_by_id(session, target_user_id)
            if target_user is None or not target_user.is_active:
                raise MembershipValidationError(
                    "Cannot reactivate membership for an inactive user.",
                    error_code="USER_INACTIVE",
                )
            if not program.is_active:
                raise ProgramInactiveError("Study program is inactive.")
            institution = self._institution_repo.get_by_id(session, program.institution_id)
            if institution is None or not institution.is_active:
                raise InstitutionInactiveError("Institution is inactive.")
            now_utc = datetime.now(UTC)
            if membership.expires_at is not None and membership.expires_at <= now_utc:
                raise InvalidMembershipTransitionError(
                    "Cannot reactivate an expired membership without extending or "
                    "clearing expires_at.",
                    error_code="MEMBERSHIP_EXPIRED",
                )
            action = "membership.reactivated"
        else:
            raise MembershipValidationError("Unsupported membership status transition.")

        membership.status = target_status.value
        updated = self._membership_repo.flush_changes(session, membership)

        metadata: dict[str, object] = {
            "target_user_id": target_user_id,
            "previous_status": previous_status.value,
            "new_status": updated.status,
            "role": updated.role,
        }
        if reason_code:
            metadata["reason_code"] = reason_code

        self._audit_service.record_event(
            session,
            actor=audit_actor,
            action=action,
            resource_type="user_program_membership",
            resource_id=updated.id,
            institution_id=program.institution_id,
            study_program_id=program.id,
            outcome=AuditOutcome.SUCCEEDED,
            metadata=metadata,
        )
        return MembershipRecordSummary.from_models(updated, program)

    def apply_patch(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        target_user_id: uuid.UUID,
        membership_id: uuid.UUID,
        role: ProgramMembershipRole | str | None = None,
        status: MembershipStatus | str | None = None,
        expires_at: datetime | None | object = _UNSET,
        reason_code: str | None = None,
        request_id: str | None = None,
    ) -> MembershipRecordSummary:
        """Apply one or more membership updates in a single atomic transaction."""
        self._require_admin_actor(actor, request_id=request_id)
        if role is None and status is None and expires_at is _UNSET:
            raise MembershipValidationError(
                "At least one of role, status, or expires_at must be supplied.",
                error_code="EMPTY_MEMBERSHIP_PATCH",
            )

        requested_status = _normalize_status(status) if status is not None else None
        membership, program = self._load_owned_membership_locked(
            session,
            target_user_id=target_user_id,
            membership_id=membership_id,
        )
        summary = MembershipRecordSummary.from_models(membership, program)

        # If reactivating while extending/clearing expires_at, record expiry change cleanly.
        if requested_status == MembershipStatus.ACTIVE:
            if (
                expires_at is not _UNSET
                and membership.expires_at is not None
                and membership.expires_at <= datetime.now(UTC)
            ):
                now_utc = datetime.now(UTC)
                normalized_expiry = _normalize_future_utc_expiry(
                    expires_at,  # type: ignore[arg-type]
                    now_utc=now_utc,
                )
                previous_expiry = membership.expires_at
                membership.expires_at = normalized_expiry
                if previous_expiry != normalized_expiry:
                    membership.granted_by_user_id = actor.user_id
                    membership.granted_at = now_utc
                self._membership_repo.flush_changes(session, membership)
                if previous_expiry != normalized_expiry:
                    audit_actor = self._require_admin_actor(actor, request_id=request_id)
                    meta: dict[str, object] = {
                        "target_user_id": target_user_id,
                        "previous_expires_at": previous_expiry,
                        "new_expires_at": normalized_expiry,
                    }
                    if reason_code:
                        meta["reason_code"] = reason_code
                    self._audit_service.record_event(
                        session,
                        actor=audit_actor,
                        action="membership.expiry_changed",
                        resource_type="user_program_membership",
                        resource_id=membership.id,
                        institution_id=program.institution_id,
                        study_program_id=program.id,
                        outcome=AuditOutcome.SUCCEEDED,
                        metadata=meta,
                    )
                summary = self.reactivate_membership(
                    session,
                    actor=actor,
                    target_user_id=target_user_id,
                    membership_id=membership_id,
                    reason_code=reason_code,
                    request_id=request_id,
                )
            else:
                summary = self.reactivate_membership(
                    session,
                    actor=actor,
                    target_user_id=target_user_id,
                    membership_id=membership_id,
                    reason_code=reason_code,
                    request_id=request_id,
                )
                if expires_at is not _UNSET:
                    summary = self.update_expiry(
                        session,
                        actor=actor,
                        target_user_id=target_user_id,
                        membership_id=membership_id,
                        expires_at=expires_at,  # type: ignore[arg-type]
                        reason_code=reason_code,
                        request_id=request_id,
                    )
            if role is not None:
                summary = self.change_role(
                    session,
                    actor=actor,
                    target_user_id=target_user_id,
                    membership_id=membership_id,
                    role=role,
                    reason_code=reason_code,
                    request_id=request_id,
                )
            return summary

        if expires_at is not _UNSET and (
            membership.expires_at is not None and membership.expires_at <= datetime.now(UTC)
        ):
            summary = self.update_expiry(
                session,
                actor=actor,
                target_user_id=target_user_id,
                membership_id=membership_id,
                expires_at=expires_at,  # type: ignore[arg-type]
                reason_code=reason_code,
                request_id=request_id,
            )
            expires_at = _UNSET
        if role is not None:
            summary = self.change_role(
                session,
                actor=actor,
                target_user_id=target_user_id,
                membership_id=membership_id,
                role=role,
                reason_code=reason_code,
                request_id=request_id,
            )
        if expires_at is not _UNSET:
            summary = self.update_expiry(
                session,
                actor=actor,
                target_user_id=target_user_id,
                membership_id=membership_id,
                expires_at=expires_at,  # type: ignore[arg-type]
                reason_code=reason_code,
                request_id=request_id,
            )
        if requested_status == MembershipStatus.SUSPENDED:
            summary = self.suspend_membership(
                session,
                actor=actor,
                target_user_id=target_user_id,
                membership_id=membership_id,
                reason_code=reason_code,
                request_id=request_id,
            )
        elif requested_status == MembershipStatus.REVOKED:
            summary = self.revoke_membership(
                session,
                actor=actor,
                target_user_id=target_user_id,
                membership_id=membership_id,
                reason_code=reason_code,
                request_id=request_id,
            )
        return summary
