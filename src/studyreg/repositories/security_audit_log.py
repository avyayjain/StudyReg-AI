"""Append-only repository for `studyreg.security_audit_logs`."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.models import AuditActorType, AuditOutcome, SecurityAuditLog
from studyreg.repositories.exceptions import raise_translated_integrity_error

MAX_AUDIT_LIST_LIMIT = 100


def _validate_pagination(limit: int, offset: int) -> tuple[int, int]:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (1 <= limit <= MAX_AUDIT_LIST_LIMIT)
    ):
        raise ValueError(f"limit must be an integer in [1, {MAX_AUDIT_LIST_LIMIT}].")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer.")
    return limit, offset


def _build_audit_filters(
    *,
    action: str | None = None,
    outcome: AuditOutcome | str | None = None,
    actor_type: AuditActorType | str | None = None,
    actor_user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: uuid.UUID | None = None,
    institution_id: uuid.UUID | None = None,
    study_program_id: uuid.UUID | None = None,
) -> list[Any]:
    filters: list[Any] = []
    if action is not None:
        cleaned_action = action.strip()
        if not cleaned_action or len(cleaned_action) > 100:
            raise ValueError("action filter must be between 1 and 100 non-whitespace characters.")
        filters.append(SecurityAuditLog.action == cleaned_action)
    if outcome is not None:
        normalized_outcome = AuditOutcome(outcome)
        filters.append(SecurityAuditLog.outcome == normalized_outcome.value)
    if actor_type is not None:
        normalized_actor_type = AuditActorType(actor_type)
        filters.append(SecurityAuditLog.actor_type == normalized_actor_type.value)
    if actor_user_id is not None:
        filters.append(SecurityAuditLog.actor_user_id == actor_user_id)
    if resource_type is not None:
        cleaned_type = resource_type.strip()
        if not cleaned_type or len(cleaned_type) > 64:
            raise ValueError(
                "resource_type filter must be between 1 and 64 non-whitespace characters."
            )
        filters.append(SecurityAuditLog.resource_type == cleaned_type)
    if resource_id is not None:
        filters.append(SecurityAuditLog.resource_id == resource_id)
    if institution_id is not None:
        filters.append(SecurityAuditLog.institution_id == institution_id)
    if study_program_id is not None:
        filters.append(SecurityAuditLog.study_program_id == study_program_id)
    return filters


class SecurityAuditLogRepository:
    """Append-only parameterized repository for `studyreg.security_audit_logs`.

    No update or delete operations are exposed; PostgreSQL runtime privileges
    separately deny `UPDATE`, `DELETE`, and `TRUNCATE` to `studyreg_app`.
    """

    def append(self, session: Session, entry: SecurityAuditLog) -> SecurityAuditLog:
        """Persist a new SecurityAuditLog inside the caller's transaction (`flush()` only)."""
        try:
            session.add(entry)
            session.flush()
            session.refresh(entry)
        except IntegrityError as exc:
            raise_translated_integrity_error(exc, context="SecurityAuditLog append")
        return entry

    def list_logs(
        self,
        session: Session,
        *,
        action: str | None = None,
        outcome: AuditOutcome | str | None = None,
        actor_type: AuditActorType | str | None = None,
        actor_user_id: uuid.UUID | None = None,
        resource_type: str | None = None,
        resource_id: uuid.UUID | None = None,
        institution_id: uuid.UUID | None = None,
        study_program_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SecurityAuditLog]:
        """List audit logs ordered newest-first with deterministic `(occurred_at DESC, id DESC)`."""
        valid_limit, valid_offset = _validate_pagination(limit, offset)
        filters = _build_audit_filters(
            action=action,
            outcome=outcome,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            institution_id=institution_id,
            study_program_id=study_program_id,
        )
        stmt = (
            select(SecurityAuditLog)
            .where(*filters)
            .order_by(SecurityAuditLog.occurred_at.desc(), SecurityAuditLog.id.desc())
            .limit(valid_limit)
            .offset(valid_offset)
        )
        return list(session.scalars(stmt).all())

    def count_logs(
        self,
        session: Session,
        *,
        action: str | None = None,
        outcome: AuditOutcome | str | None = None,
        actor_type: AuditActorType | str | None = None,
        actor_user_id: uuid.UUID | None = None,
        resource_type: str | None = None,
        resource_id: uuid.UUID | None = None,
        institution_id: uuid.UUID | None = None,
        study_program_id: uuid.UUID | None = None,
    ) -> int:
        """Count audit logs matching the supplied filters."""
        filters = _build_audit_filters(
            action=action,
            outcome=outcome,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            institution_id=institution_id,
            study_program_id=study_program_id,
        )
        stmt = select(func.count()).select_from(SecurityAuditLog).where(*filters)
        return int(session.scalar(stmt) or 0)
