"""Immutable identity and principal models separating human, worker, and guest actors."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from studyreg.models.enums import GlobalRole, MembershipStatus, ProgramMembershipRole


def _ensure_utc_now(at_time: datetime | None) -> datetime:
    if at_time is None:
        return datetime.now(UTC)
    if at_time.tzinfo is None or at_time.utcoffset() is None:
        raise ValueError("at_time must be a timezone-aware datetime.")
    return at_time.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class VerifiedExternalIdentity:
    """Verified bearer-token identity returned by an IdentityProvider (never holds raw JWT)."""

    issuer: str
    external_subject: str
    expires_at: datetime
    issued_at: datetime | None = None
    not_before: datetime | None = None
    authorized_party: str | None = None
    client_id: str | None = None
    scopes: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ProgramMembershipGrant:
    """Authoritative database program-membership grant attached to a HumanPrincipal."""

    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    role: ProgramMembershipRole
    status: MembershipStatus
    granted_at: datetime
    expires_at: datetime | None = None

    def is_active_at(self, at_time: datetime | None = None) -> bool:
        """Return True iff grant status is active and not expired at `at_time`."""
        check_time = _ensure_utc_now(at_time)
        if self.status is not MembershipStatus.ACTIVE:
            return False
        if self.expires_at is None:
            return True
        expiry = (
            self.expires_at.replace(tzinfo=UTC)
            if self.expires_at.tzinfo is None
            else self.expires_at.astimezone(UTC)
        )
        return expiry > check_time


@dataclass(frozen=True, slots=True)
class HumanPrincipal:
    """Authenticated human user resolved against PostgreSQL `users` and memberships."""

    user_id: uuid.UUID
    issuer: str
    external_subject: str
    global_role: GlobalRole | None
    is_active: bool
    memberships: tuple[ProgramMembershipGrant, ...]
    token_expires_at: datetime

    @property
    def is_platform_admin(self) -> bool:
        """Return True iff active human holds database `global_role == 'platform_admin'`."""
        return self.is_active and self.global_role is GlobalRole.PLATFORM_ADMIN

    def active_membership_for(
        self,
        study_program_id: uuid.UUID,
        *,
        at_time: datetime | None = None,
    ) -> ProgramMembershipGrant | None:
        """Return the active, unexpired membership grant for `study_program_id`, if any."""
        if not self.is_active:
            return None
        check_time = _ensure_utc_now(at_time)
        for grant in self.memberships:
            if grant.study_program_id == study_program_id and grant.is_active_at(check_time):
                return grant
        return None


@dataclass(frozen=True, slots=True)
class WorkerServicePrincipal:
    """Authenticated machine worker identity (distinct from human users and DB roles)."""

    issuer: str
    service_subject: str
    client_id: str
    scopes: frozenset[str]
    token_expires_at: datetime
    worker_id: str | None = None


@dataclass(frozen=True, slots=True)
class AnonymousPrincipal:
    """Explicit unauthenticated guest principal constructed only when explicitly enabled."""

    authenticated: Literal[False] = False
    is_anonymous: Literal[True] = True


AuthenticatedPrincipal = HumanPrincipal | WorkerServicePrincipal | AnonymousPrincipal
