"""Pure-Python regulation applicability and visibility domain rules.

Database constraints enforce cross-institution integrity, disallow explicit
links for `institution_wide` regulations, and cap `program_specific` links at 1.
Minimum cardinality at activation/publication (`program_specific == 1`,
`shared >= 2`) must be enforced by future application services while holding a
`SELECT ... FOR UPDATE` lock on the parent `regulations` row in the same
PostgreSQL transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from studyreg.domain.exceptions import (
    ApplicabilityCardinalityError,
    DomainValidationError,
    InstitutionMismatchError,
    InvalidApplicabilityScopeError,
    InvalidRegulationVisibilityError,
)


class ApplicabilityScope(StrEnum):
    """Scope governing how a regulation binds to academic programs."""

    PROGRAM_SPECIFIC = "program_specific"
    SHARED = "shared"
    INSTITUTION_WIDE = "institution_wide"


class RegulationVisibility(StrEnum):
    """Visibility classification governing who may access a regulation."""

    PUBLIC = "public"
    PROGRAM_MEMBERS = "program_members"
    STAFF_ONLY = "staff_only"
    ADMIN_ONLY = "admin_only"


@dataclass(frozen=True, slots=True)
class ApplicabilityEvaluation:
    """Validated summary of a regulation's applicability configuration."""

    scope: ApplicabilityScope
    is_published_or_active: bool
    linked_program_ids: tuple[uuid.UUID, ...]
    applies_institution_wide: bool


def parse_applicability_scope(raw_scope: object) -> ApplicabilityScope:
    """Parse and validate a raw applicability scope value strictly."""
    if not isinstance(raw_scope, str):
        raise InvalidApplicabilityScopeError(raw_scope)
    normalized = raw_scope.strip()
    if normalized != raw_scope or not normalized:
        raise InvalidApplicabilityScopeError(raw_scope)
    try:
        return ApplicabilityScope(normalized)
    except ValueError as exc:
        raise InvalidApplicabilityScopeError(raw_scope) from exc


def parse_regulation_visibility(raw_visibility: object) -> RegulationVisibility:
    """Parse and validate a raw regulation visibility value strictly."""
    if not isinstance(raw_visibility, str):
        raise InvalidRegulationVisibilityError(raw_visibility)
    normalized = raw_visibility.strip()
    if normalized != raw_visibility or not normalized:
        raise InvalidRegulationVisibilityError(raw_visibility)
    try:
        return RegulationVisibility(normalized)
    except ValueError as exc:
        raise InvalidRegulationVisibilityError(raw_visibility) from exc


def validate_regulation_applicability(
    *,
    scope: ApplicabilityScope | str,
    linked_program_ids: Sequence[uuid.UUID] = (),
    is_published_or_active: bool = False,
    regulation_id: uuid.UUID | None = None,
    regulation_institution_id: uuid.UUID | None = None,
    linked_program_institution_ids: Sequence[uuid.UUID] | None = None,
) -> ApplicabilityEvaluation:
    """Validate applicability scope, link uniqueness, institution match, and cardinality."""
    if isinstance(is_published_or_active, bool) is False:
        raise DomainValidationError(
            "is_published_or_active must be a boolean.",
            error_code="INVALID_ACTIVATION_FLAG",
        )

    parsed_scope = (
        scope if isinstance(scope, ApplicabilityScope) else parse_applicability_scope(scope)
    )

    seen_ids: set[uuid.UUID] = set()
    ordered_ids: list[uuid.UUID] = []
    for pid in linked_program_ids:
        if not isinstance(pid, uuid.UUID):
            raise DomainValidationError(
                "linked_program_ids entries must be UUID instances.",
                error_code="INVALID_PROGRAM_ID",
            )
        if pid in seen_ids:
            raise DomainValidationError(
                f"Duplicate study program link for regulation applicability: {pid}.",
                error_code="DUPLICATE_PROGRAM_LINK",
                context={"study_program_id": str(pid)},
            )
        seen_ids.add(pid)
        ordered_ids.append(pid)

    if linked_program_institution_ids is not None:
        if len(linked_program_institution_ids) != len(ordered_ids):
            raise DomainValidationError(
                "linked_program_institution_ids must align 1:1 with linked_program_ids.",
                error_code="INSTITUTION_LIST_LENGTH_MISMATCH",
            )
        if regulation_institution_id is not None:
            for pid, prog_inst_id in zip(ordered_ids, linked_program_institution_ids, strict=True):
                if prog_inst_id != regulation_institution_id:
                    raise InstitutionMismatchError(
                        expected_institution_id=regulation_institution_id,
                        actual_institution_id=prog_inst_id,
                        study_program_id=pid,
                        regulation_id=regulation_id,
                    )

    count = len(ordered_ids)

    if parsed_scope is ApplicabilityScope.INSTITUTION_WIDE:
        if count != 0:
            raise ApplicabilityCardinalityError(
                "institution_wide regulations cannot have explicit program links.",
                scope=parsed_scope.value,
                link_count=count,
                is_published_or_active=is_published_or_active,
                min_required=0,
                max_allowed=0,
                regulation_id=regulation_id,
            )
        return ApplicabilityEvaluation(
            scope=parsed_scope,
            is_published_or_active=is_published_or_active,
            linked_program_ids=(),
            applies_institution_wide=True,
        )

    if parsed_scope is ApplicabilityScope.PROGRAM_SPECIFIC:
        if count > 1:
            raise ApplicabilityCardinalityError(
                "program_specific regulations allow at most one linked study program.",
                scope=parsed_scope.value,
                link_count=count,
                is_published_or_active=is_published_or_active,
                min_required=1 if is_published_or_active else 0,
                max_allowed=1,
                regulation_id=regulation_id,
            )
        if is_published_or_active and count != 1:
            raise ApplicabilityCardinalityError(
                "Activated or published program_specific regulations require exactly "
                "one linked program.",
                scope=parsed_scope.value,
                link_count=count,
                is_published_or_active=is_published_or_active,
                min_required=1,
                max_allowed=1,
                regulation_id=regulation_id,
            )
        return ApplicabilityEvaluation(
            scope=parsed_scope,
            is_published_or_active=is_published_or_active,
            linked_program_ids=tuple(ordered_ids),
            applies_institution_wide=False,
        )

    # ApplicabilityScope.SHARED
    if is_published_or_active and count < 2:
        raise ApplicabilityCardinalityError(
            "Activated or published shared regulations require at least two linked programs.",
            scope=parsed_scope.value,
            link_count=count,
            is_published_or_active=is_published_or_active,
            min_required=2,
            max_allowed=None,
            regulation_id=regulation_id,
        )
    return ApplicabilityEvaluation(
        scope=parsed_scope,
        is_published_or_active=is_published_or_active,
        linked_program_ids=tuple(ordered_ids),
        applies_institution_wide=False,
    )


def assert_can_attach_program_link(
    *,
    scope: ApplicabilityScope | str,
    existing_linked_program_ids: Sequence[uuid.UUID],
    candidate_program_id: uuid.UUID,
    regulation_id: uuid.UUID | None = None,
    regulation_institution_id: uuid.UUID | None = None,
    candidate_program_institution_id: uuid.UUID | None = None,
) -> None:
    """Validate whether attaching `candidate_program_id` is permissible for `scope`."""
    parsed_scope = (
        scope if isinstance(scope, ApplicabilityScope) else parse_applicability_scope(scope)
    )
    if (
        regulation_institution_id is not None
        and candidate_program_institution_id is not None
        and candidate_program_institution_id != regulation_institution_id
    ):
        raise InstitutionMismatchError(
            expected_institution_id=regulation_institution_id,
            actual_institution_id=candidate_program_institution_id,
            study_program_id=candidate_program_id,
            regulation_id=regulation_id,
        )
    combined = [*existing_linked_program_ids, candidate_program_id]
    validate_regulation_applicability(
        scope=parsed_scope,
        linked_program_ids=combined,
        is_published_or_active=False,
        regulation_id=regulation_id,
    )
