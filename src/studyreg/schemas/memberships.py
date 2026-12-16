"""Pydantic schemas for Platform Administrator membership administration endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from studyreg.models import MembershipStatus, ProgramMembershipRole


class MembershipResponse(BaseModel):
    """Sanitized representation of a user's study-program membership."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    user_id: uuid.UUID
    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    program_code: str
    program_title: str
    role: ProgramMembershipRole
    status: MembershipStatus
    granted_by_user_id: uuid.UUID | None = None
    granted_at: datetime
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MembershipListResponse(BaseModel):
    """List of memberships assigned to a target user."""

    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    items: list[MembershipResponse]


class GrantMembershipRequest(BaseModel):
    """Validated request body for granting a program membership."""

    model_config = ConfigDict(extra="forbid")

    study_program_id: uuid.UUID
    role: ProgramMembershipRole
    expires_at: datetime | None = None
    reason_code: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9._-]+$",
    )


class PatchMembershipRequest(BaseModel):
    """Validated partial-update payload for changing role, status, or expiry."""

    model_config = ConfigDict(extra="forbid")

    role: ProgramMembershipRole | None = None
    status: MembershipStatus | None = None
    expires_at: datetime | None = None
    reason_code: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9._-]+$",
    )

    @model_validator(mode="after")
    def _validate_updates(self) -> PatchMembershipRequest:
        has_role = "role" in self.model_fields_set
        has_status = "status" in self.model_fields_set
        has_expiry = "expires_at" in self.model_fields_set

        if not (has_role or has_status or has_expiry):
            raise ValueError("At least one of role, status, or expires_at must be provided.")
        if has_role and self.role is None:
            raise ValueError("role cannot be null when explicitly provided.")
        if has_status and self.status is None:
            raise ValueError("status cannot be null when explicitly provided.")
        return self
