"""Pure-Python RBAC and multi-program authorization policy evaluation."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from studyreg.domain.applicability import RegulationVisibility, parse_regulation_visibility
from studyreg.models.enums import ProgramMembershipRole
from studyreg.security.exceptions import (
    AnonymousAccessDeniedError,
    AuthorizationError,
    CoordinatorAuthorizationError,
    InstitutionWideForbiddenError,
    PlatformAdminRequiredError,
    ProgramAccessDeniedError,
    VisibilityDeniedError,
    WorkerAuthorizationError,
)
from studyreg.security.principals import (
    AnonymousPrincipal,
    AuthenticatedPrincipal,
    HumanPrincipal,
    WorkerServicePrincipal,
)


def _require_human(principal: AuthenticatedPrincipal) -> HumanPrincipal:
    if isinstance(principal, WorkerServicePrincipal):
        raise WorkerAuthorizationError(
            "Worker service identities cannot perform human user actions."
        )
    if isinstance(principal, AnonymousPrincipal):
        raise AnonymousAccessDeniedError()
    if not isinstance(principal, HumanPrincipal):
        raise AuthorizationError("Authenticated human principal is required.")
    if not principal.is_active:
        raise AuthorizationError("User account is inactive.", error_code="INACTIVE_USER")
    return principal


class AuthorizationPolicy:
    """Evaluates program, visibility, admin, coordinator, and worker permissions cleanly."""

    def require_platform_admin(self, principal: AuthenticatedPrincipal) -> HumanPrincipal:
        """Require an active HumanPrincipal holding global role `platform_admin`."""
        human = _require_human(principal)
        if not human.is_platform_admin:
            raise PlatformAdminRequiredError()
        return human

    def permitted_visibilities_for_program(
        self,
        principal: AuthenticatedPrincipal,
        *,
        study_program_id: uuid.UUID,
        at_time: datetime | None = None,
    ) -> frozenset[RegulationVisibility]:
        """Compute exact regulation visibility levels allowed for `principal` on a program.

        Rules:
        - `WorkerServicePrincipal`: denied (`WorkerAuthorizationError`).
        - `AnonymousPrincipal`: `public` only (caller must ensure opt-in config enabled).
        - `Platform Administrator`: all 4 visibility levels across all programs.
        - Active `Program Coordinator` / `Faculty` member: `public`, `program_members`,
          and `staff_only` (`admin_only` remains Platform Administrator-only; coordinator
          draft access is deferred pending an explicit draft lifecycle marker).
        - Active `Student` member: `public` and `program_members`.
        - Authenticated human without active membership in `study_program_id`: `public` only.
        """
        if isinstance(principal, WorkerServicePrincipal):
            raise WorkerAuthorizationError(
                "Worker service identities do not hold human visibility permissions."
            )
        if isinstance(principal, AnonymousPrincipal):
            return frozenset({RegulationVisibility.PUBLIC})
        if not isinstance(principal, HumanPrincipal):
            raise AuthorizationError("Unsupported principal type.")
        if not principal.is_active:
            raise AuthorizationError("User account is inactive.", error_code="INACTIVE_USER")

        if principal.is_platform_admin:
            return frozenset(RegulationVisibility)

        grant = principal.active_membership_for(study_program_id, at_time=at_time)
        if grant is None:
            return frozenset({RegulationVisibility.PUBLIC})

        if grant.role in (
            ProgramMembershipRole.PROGRAM_COORDINATOR,
            ProgramMembershipRole.FACULTY,
        ):
            return frozenset(
                {
                    RegulationVisibility.PUBLIC,
                    RegulationVisibility.PROGRAM_MEMBERS,
                    RegulationVisibility.STAFF_ONLY,
                }
            )
        if grant.role is ProgramMembershipRole.STUDENT:
            return frozenset(
                {
                    RegulationVisibility.PUBLIC,
                    RegulationVisibility.PROGRAM_MEMBERS,
                }
            )
        return frozenset({RegulationVisibility.PUBLIC})

    def require_program_access(
        self,
        principal: AuthenticatedPrincipal,
        *,
        study_program_id: uuid.UUID,
        allow_public_only: bool = False,
        at_time: datetime | None = None,
    ) -> AuthenticatedPrincipal:
        """Verify access to `study_program_id` (fails closed without active membership)."""
        if isinstance(principal, WorkerServicePrincipal):
            raise WorkerAuthorizationError(
                "Worker service identities cannot access human program endpoints."
            )
        if isinstance(principal, AnonymousPrincipal):
            if allow_public_only:
                return principal
            raise AnonymousAccessDeniedError()

        human = _require_human(principal)
        if human.is_platform_admin:
            return human
        if human.active_membership_for(study_program_id, at_time=at_time) is not None:
            return human
        if allow_public_only:
            return human
        raise ProgramAccessDeniedError()

    def require_visibility_access(
        self,
        principal: AuthenticatedPrincipal,
        *,
        study_program_id: uuid.UUID,
        visibility: RegulationVisibility | str,
        at_time: datetime | None = None,
    ) -> None:
        """Enforce visibility access (`public | program_members | staff_only | admin_only`)."""
        try:
            target_visibility = (
                visibility
                if isinstance(visibility, RegulationVisibility)
                else parse_regulation_visibility(visibility)
            )
        except Exception:
            raise VisibilityDeniedError() from None

        allowed = self.permitted_visibilities_for_program(
            principal,
            study_program_id=study_program_id,
            at_time=at_time,
        )
        if target_visibility not in allowed:
            raise VisibilityDeniedError()

    def require_program_coordinator(
        self,
        principal: AuthenticatedPrincipal,
        *,
        study_program_id: uuid.UUID,
        at_time: datetime | None = None,
    ) -> HumanPrincipal:
        """Require Platform Administrator or active Program Coordinator on `study_program_id`."""
        human = _require_human(principal)
        if human.is_platform_admin:
            return human

        grant = human.active_membership_for(study_program_id, at_time=at_time)
        if grant is None or grant.role is not ProgramMembershipRole.PROGRAM_COORDINATOR:
            raise CoordinatorAuthorizationError()
        return human

    def require_multi_program_write_access(
        self,
        principal: AuthenticatedPrincipal,
        *,
        study_program_ids: Sequence[uuid.UUID],
        at_time: datetime | None = None,
    ) -> HumanPrincipal:
        """Require coordinator authority on EVERY affected program (or Platform Admin)."""
        human = _require_human(principal)
        if human.is_platform_admin:
            return human

        unique_ids = tuple(dict.fromkeys(study_program_ids))
        if not unique_ids:
            raise CoordinatorAuthorizationError(
                "At least one target study program is required for coordinator write access.",
                error_code="MULTI_PROGRAM_ACCESS_DENIED",
            )
        for pid in unique_ids:
            grant = human.active_membership_for(pid, at_time=at_time)
            if grant is None or grant.role is not ProgramMembershipRole.PROGRAM_COORDINATOR:
                raise CoordinatorAuthorizationError(
                    "Coordinator membership is required for every affected study program.",
                    error_code="MULTI_PROGRAM_ACCESS_DENIED",
                )
        return human

    def require_institution_wide_write_access(
        self,
        principal: AuthenticatedPrincipal,
    ) -> HumanPrincipal:
        """Restrict institution-wide regulation writes strictly to Platform Administrators."""
        human = _require_human(principal)
        if not human.is_platform_admin:
            raise InstitutionWideForbiddenError()
        return human

    def require_worker_scope(
        self,
        principal: AuthenticatedPrincipal,
        *,
        required_scopes: Sequence[str] | str,
    ) -> WorkerServicePrincipal:
        """Require a WorkerServicePrincipal holding every required narrow worker scope."""
        if not isinstance(principal, WorkerServicePrincipal):
            raise WorkerAuthorizationError(
                "Worker service credentials are required.",
                error_code="WORKER_SCOPE_DENIED",
            )
        if isinstance(required_scopes, str):
            required = tuple(s.strip() for s in required_scopes.split() if s.strip())
        else:
            required = tuple(s.strip() for s in required_scopes if isinstance(s, str) and s.strip())
        if not required:
            raise WorkerAuthorizationError(
                "At least one worker scope requirement must be specified.",
                error_code="WORKER_SCOPE_DENIED",
            )
        if not all(scope in principal.scopes for scope in required):
            raise WorkerAuthorizationError(
                "Worker principal lacks required operational scope.",
                error_code="WORKER_SCOPE_DENIED",
            )
        return principal
