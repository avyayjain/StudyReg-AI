"""Authorization-derived retrieval scope and SQL pre-filter helpers."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date

from sqlalchemy.orm import Session

from studyreg.models import Institution, StudyProgram
from studyreg.retrieval.schemas import RetrievalScope
from studyreg.security.authorization import AuthorizationPolicy
from studyreg.security.principals import AuthenticatedPrincipal, HumanPrincipal


def build_retrieval_scope(
    principal: AuthenticatedPrincipal,
    *,
    session: Session,
    study_program_id: uuid.UUID,
    institution_id: uuid.UUID,
    regulation_version_id: uuid.UUID | None = None,
    effective_on: date | None = None,
    effective_corpus_fingerprint: str | None = None,
    policy: AuthorizationPolicy | None = None,
) -> RetrievalScope:
    """Build a fail-closed scope using existing authorization and active catalog records."""

    auth = policy or AuthorizationPolicy()
    auth.require_program_access(
        principal,
        study_program_id=study_program_id,
        allow_public_only=True,
    )
    permitted = auth.permitted_visibilities_for_program(
        principal,
        study_program_id=study_program_id,
    )

    program = session.get(StudyProgram, study_program_id)
    if program is None or not program.is_active:
        raise ValueError("Study program is unavailable.")
    institution = session.get(Institution, institution_id)
    if institution is None or not institution.is_active:
        raise ValueError("Institution is unavailable.")
    if program.institution_id != institution_id:
        raise ValueError("Study program and institution do not match.")
    if isinstance(principal, HumanPrincipal) and not principal.is_platform_admin:
        grant = principal.active_membership_for(study_program_id, at_time=None)
        if grant is not None and grant.institution_id != institution_id:
            raise ValueError("Membership institution does not match retrieval institution.")

    effective_fingerprint = effective_corpus_fingerprint
    if effective_fingerprint is None:
        effective_fingerprint = hashlib.sha256(
            f"program:{program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}".encode()
        ).hexdigest()

    if effective_on is None:
        effective_on = date.today()

    return RetrievalScope(
        study_program_id=study_program_id,
        institution_id=institution_id,
        permitted_visibilities=tuple(visibility.value for visibility in permitted),
        regulation_version_id=regulation_version_id,
        effective_on=effective_on,
        effective_corpus_fingerprint=effective_fingerprint,
    )
