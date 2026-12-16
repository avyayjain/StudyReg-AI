"""Service resolving verified external identities into database HumanPrincipals.

Caller owns the PostgreSQL transaction (`session.commit()` / `session.rollback()`).
When `resolve_human_principal()` provisions a first-time verified user (`created=True`),
the caller (for example, the FastAPI authentication dependency layer) must commit cleanly
to persist the new unprivileged User row. Initial `platform_admin` assignment is strictly
an explicit out-of-band operator bootstrap operation; this service never derives `global_role`
or program memberships from external IdP claims.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from studyreg.models.enums import GlobalRole, MembershipStatus, ProgramMembershipRole
from studyreg.repositories import UserProgramMembershipRepository, UserRepository
from studyreg.security.exceptions import InactiveUserError
from studyreg.security.principals import (
    HumanPrincipal,
    ProgramMembershipGrant,
    VerifiedExternalIdentity,
)


class IdentityResolutionService:
    """Maps a VerifiedExternalIdentity to an authoritative database HumanPrincipal."""

    def __init__(
        self,
        *,
        user_repo: UserRepository | None = None,
        membership_repo: UserProgramMembershipRepository | None = None,
    ) -> None:
        self._user_repo = user_repo or UserRepository()
        self._membership_repo = membership_repo or UserProgramMembershipRepository()

    def resolve_human_principal(
        self,
        session: Session,
        identity: VerifiedExternalIdentity,
        *,
        now_utc: datetime | None = None,
    ) -> tuple[HumanPrincipal, bool]:
        """Resolve or atomically provision a User and load active program memberships."""
        check_time = (
            datetime.now(UTC)
            if now_utc is None
            else (
                now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)
            )
        )

        user, created = self._user_repo.get_or_create_by_identity(
            session,
            issuer=identity.issuer,
            external_subject=identity.external_subject,
        )
        if not user.is_active:
            raise InactiveUserError("Authenticated user account is deactivated.")

        active_rows = self._membership_repo.get_active_for_user(
            session,
            user_id=user.id,
            now_utc=check_time,
        )
        grants = tuple(
            ProgramMembershipGrant(
                study_program_id=membership.study_program_id,
                institution_id=institution_id,
                role=ProgramMembershipRole(membership.role),
                status=MembershipStatus(membership.status),
                granted_at=membership.granted_at,
                expires_at=membership.expires_at,
            )
            for membership, institution_id in active_rows
        )
        global_role = GlobalRole(user.global_role) if user.global_role is not None else None
        principal = HumanPrincipal(
            user_id=user.id,
            issuer=user.issuer,
            external_subject=user.external_subject,
            global_role=global_role,
            is_active=user.is_active,
            memberships=grants,
            token_expires_at=identity.expires_at,
        )
        return principal, created
