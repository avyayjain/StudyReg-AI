"""Protected current-user identity endpoint."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from studyreg.api.dependencies import get_current_human_principal
from studyreg.models import MembershipStatus
from studyreg.schemas import MeMembershipItem, MeResponse
from studyreg.security import HumanPrincipal

router = APIRouter(prefix="/api/v1", tags=["identity"])


@router.get(
    "/me",
    response_model=MeResponse,
    summary="Return the authenticated user's internal profile and active memberships",
)
def get_me(
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
) -> MeResponse:
    """Return safe internal user identity and active unexpired program memberships."""
    now_utc = datetime.now(UTC)
    active_memberships = [
        MeMembershipItem(
            study_program_id=grant.study_program_id,
            institution_id=grant.institution_id,
            role=grant.role,
            status=grant.status,
            expires_at=grant.expires_at,
        )
        for grant in principal.memberships
        if grant.status == MembershipStatus.ACTIVE
        and (grant.expires_at is None or grant.expires_at > now_utc)
    ]
    return MeResponse(
        user_id=principal.user_id,
        global_role=principal.global_role,
        is_active=principal.is_active,
        memberships=active_memberships,
    )
