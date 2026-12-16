"""Pydantic schemas for authenticated user identity endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from studyreg.models import GlobalRole, MembershipStatus, ProgramMembershipRole


class MeMembershipItem(BaseModel):
    """Sanitized active program membership summary for `/api/v1/me`."""

    model_config = ConfigDict(extra="forbid")

    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    role: ProgramMembershipRole
    status: MembershipStatus
    expires_at: datetime | None = None


class MeResponse(BaseModel):
    """Sanitized internal user identity payload (never exposes external claims or tokens)."""

    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    global_role: GlobalRole | None = None
    is_active: bool
    memberships: list[MeMembershipItem]
