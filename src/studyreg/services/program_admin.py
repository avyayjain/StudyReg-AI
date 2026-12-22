"""Application service for StudyProgram administration, applicability, and corpus fingerprints.

Transaction & Deadlock-Avoidance Contract:
- Caller owns the PostgreSQL transaction (`session.commit()` / `session.rollback()`).
  This service never commits or rolls back directly, and never issues additional SQL after
  catching a database `IntegrityError` (which aborts the active PostgreSQL transaction).
- Canonical multi-row lock acquisition order (to prevent deadlocks across concurrent workers
  and admin operations):
    1. Parent `Regulation` row (`SELECT ... FOR UPDATE`) when modifying or validating a
       regulation's applicability or syncing all programs affected by that regulation.
    2. Target `Institution` row (`SELECT ... FOR UPDATE`) when recalculating
       `institutions.corpus_fingerprint`.
    3. Target `StudyProgram` rows sorted deterministically by ascending UUID
       (`StudyProgramRepository.lock_by_ids`) before mutating applicability links or
       updating `study_programs.corpus_fingerprint`.
- Shared Fingerprint Contract:
  Future Phase 1E ingestion completion (`Transaction C`) and `RegulationVersion` activation
  services must recompute affected `study_programs.corpus_fingerprint` or
  `institutions.corpus_fingerprint` inside the same PostgreSQL transaction using
  `recalculate_program_fingerprints()` / `recalculate_institution_fingerprint()` /
  `sync_fingerprints_for_regulation()` (which delegate to the canonical domain helper in
  `studyreg.domain.fingerprints`). Actual `RegulationVersion` activation transitions remain
  outside Phase 1D-B and are intentionally deferred.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from studyreg.domain import (
    EMPTY_CORPUS_FINGERPRINT,
    ApplicabilityCardinalityError,
    ApplicabilityScope,
    DomainError,
    InstitutionMismatchError,
    assert_can_attach_program_link,
    compute_effective_corpus_fingerprint,
    compute_stored_institution_corpus_fingerprint,
    compute_stored_program_corpus_fingerprint,
    validate_degree_type,
    validate_effective_date_window,
    validate_faculty,
    validate_program_code,
    validate_program_language,
    validate_program_title,
    validate_regulation_applicability,
)
from studyreg.models import ProgramRegulationApplicability, Regulation, StudyProgram
from studyreg.repositories import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    InstitutionRepository,
    ProgramApplicabilityRepository,
    RegulationRepository,
    RepositoryError,
    StudyProgramRepository,
)
from studyreg.services.exceptions import (
    ApplicabilityConflictError,
    ApplicabilityNotFoundError,
    DuplicateApplicabilityError,
    DuplicateProgramCodeError,
    InstitutionInactiveError,
    InstitutionNotFoundError,
    InstitutionScopeMismatchError,
    InvalidApplicabilityCardinalityError,
    ProgramInactiveError,
    ProgramNotFoundError,
    ProgramValidationError,
    PublishedRegulationCardinalityError,
    RegulationNotFoundError,
    ServiceError,
)

_UNSET = object()


@dataclass(frozen=True, slots=True)
class StudyProgramSummary:
    """Public service DTO representing a StudyProgram without exposing ORM internals."""

    id: uuid.UUID
    institution_id: uuid.UUID
    program_code: str
    title: str
    degree_type: str
    faculty: str | None
    default_language: str
    corpus_fingerprint: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, model: StudyProgram) -> StudyProgramSummary:
        return cls(
            id=model.id,
            institution_id=model.institution_id,
            program_code=model.program_code,
            title=model.title,
            degree_type=model.degree_type,
            faculty=model.faculty,
            default_language=model.default_language,
            corpus_fingerprint=model.corpus_fingerprint,
            is_active=model.is_active,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class ApplicabilityLinkSummary:
    """Public service DTO representing an explicit ProgramRegulationApplicability row."""

    id: uuid.UUID
    study_program_id: uuid.UUID
    regulation_id: uuid.UUID
    institution_id: uuid.UUID
    regulation_applicability_scope: str
    is_primary: bool
    effective_from: date | None
    effective_to: date | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, model: ProgramRegulationApplicability) -> ApplicabilityLinkSummary:
        return cls(
            id=model.id,
            study_program_id=model.study_program_id,
            regulation_id=model.regulation_id,
            institution_id=model.institution_id,
            regulation_applicability_scope=model.regulation_applicability_scope,
            is_primary=model.is_primary,
            effective_from=model.effective_from,
            effective_to=model.effective_to,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class RegulationSummary:
    """Public service DTO representing a Regulation without exposing ORM internals."""

    id: uuid.UUID
    institution_id: uuid.UUID
    title: str
    regulation_code: str | None
    description: str | None
    applicability_scope: str
    visibility: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, model: Regulation) -> RegulationSummary:
        return cls(
            id=model.id,
            institution_id=model.institution_id,
            title=model.title,
            regulation_code=model.regulation_code,
            description=model.description,
            applicability_scope=model.applicability_scope,
            visibility=model.visibility,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )


@dataclass(frozen=True, slots=True)
class ProgramApplicableLinkItem:
    """Combined explicit link + parent regulation view for administrative listings."""

    link: ApplicabilityLinkSummary
    regulation: RegulationSummary


@dataclass(frozen=True, slots=True)
class ProgramApplicabilityScopeResult:
    """Administrative view of all applicable regulations and fingerprints for a program."""

    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    program_corpus_fingerprint: str
    institution_corpus_fingerprint: str
    effective_corpus_fingerprint: str
    explicit_links: tuple[ProgramApplicableLinkItem, ...]
    institution_wide_regulations: tuple[RegulationSummary, ...]


@dataclass(frozen=True, slots=True)
class PublicationValidationResult:
    """Result of lock-guarded applicability cardinality validation prior to activation."""

    regulation_id: uuid.UUID
    institution_id: uuid.UUID
    applicability_scope: str
    linked_program_ids: tuple[uuid.UUID, ...]
    is_valid: bool


@dataclass(frozen=True, slots=True)
class CorpusFingerprintSyncResult:
    """Summary of stored corpus fingerprints updated inside a single transaction."""

    updated_institution_id: uuid.UUID | None
    institution_corpus_fingerprint: str | None
    updated_program_fingerprints: dict[uuid.UUID, str]


class ProgramAdminService:
    """Caller-transacted service for programs, applicability links, and corpus fingerprints."""

    def __init__(
        self,
        *,
        institution_repo: InstitutionRepository | None = None,
        program_repo: StudyProgramRepository | None = None,
        regulation_repo: RegulationRepository | None = None,
        applicability_repo: ProgramApplicabilityRepository | None = None,
    ) -> None:
        self._institution_repo = institution_repo or InstitutionRepository()
        self._program_repo = program_repo or StudyProgramRepository()
        self._regulation_repo = regulation_repo or RegulationRepository()
        self._applicability_repo = applicability_repo or ProgramApplicabilityRepository(
            institution_repo=self._institution_repo,
            program_repo=self._program_repo,
            regulation_repo=self._regulation_repo,
        )

    # ------------------------------------------------------------------
    # Program Creation & Management
    # ------------------------------------------------------------------

    def create_program(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        program_code: str,
        title: str,
        degree_type: str,
        faculty: str | None = None,
        default_language: str = "de",
        is_active: bool = True,
    ) -> StudyProgramSummary:
        """Create a StudyProgram under an existing active Institution without committing."""
        if not isinstance(is_active, bool):
            raise ProgramValidationError("is_active must be a boolean.")
        try:
            validated_code = validate_program_code(program_code)
            validated_title = validate_program_title(title)
            validated_degree = validate_degree_type(degree_type)
            validated_faculty = validate_faculty(faculty)
            validated_lang = validate_program_language(default_language)
        except DomainError as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        institution = self._institution_repo.get_by_id(
            session,
            institution_id,
            for_update=True,
            populate_existing=True,
        )
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {institution_id} was not found.")
        if not institution.is_active:
            raise InstitutionInactiveError(f"Institution {institution_id} is inactive.")

        program = StudyProgram(
            institution_id=institution_id,
            program_code=validated_code,
            title=validated_title,
            degree_type=validated_degree,
            faculty=validated_faculty,
            default_language=validated_lang,
            corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
            is_active=is_active,
        )
        try:
            created = self._program_repo.create(session, program)
        except DuplicateRecordError as exc:
            raise DuplicateProgramCodeError(
                f"Program code already exists for institution {institution_id}."
            ) from exc
        except ForeignKeyViolationError as exc:
            raise InstitutionNotFoundError(f"Institution {institution_id} was not found.") from exc
        except (ConstraintViolationError, RepositoryError) as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc
        return StudyProgramSummary.from_model(created)

    def get_program(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        institution_id: uuid.UUID | None = None,
    ) -> StudyProgramSummary:
        """Retrieve a StudyProgram with optional institution scoping check."""
        program = self._program_repo.get_by_id(session, study_program_id)
        if program is None:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        if institution_id is not None and program.institution_id != institution_id:
            raise InstitutionScopeMismatchError(
                f"Study program {study_program_id} does not belong to institution {institution_id}."
            )
        return StudyProgramSummary.from_model(program)

    def list_programs(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StudyProgramSummary]:
        """List StudyPrograms scoped to an existing Institution."""
        institution = self._institution_repo.get_by_id(session, institution_id)
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {institution_id} was not found.")
        try:
            rows = self._program_repo.list_programs(
                session,
                institution_id=institution_id,
                active_only=active_only,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise ProgramValidationError(str(exc)) from exc
        return [StudyProgramSummary.from_model(row) for row in rows]

    def update_program(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        institution_id: uuid.UUID | None = None,
        title: str | object = _UNSET,
        degree_type: str | object = _UNSET,
        faculty: str | None | object = _UNSET,
        default_language: str | object = _UNSET,
        is_active: bool | object = _UNSET,
    ) -> StudyProgramSummary:
        """Update supported metadata or active status while preserving corpus_fingerprint."""
        update_kwargs: dict[str, object] = {}
        try:
            if title is not _UNSET:
                update_kwargs["title"] = validate_program_title(title)
            if degree_type is not _UNSET:
                update_kwargs["degree_type"] = validate_degree_type(degree_type)
            if faculty is not _UNSET:
                update_kwargs["faculty"] = validate_faculty(faculty)
            if default_language is not _UNSET:
                update_kwargs["default_language"] = validate_program_language(default_language)
            if is_active is not _UNSET:
                if not isinstance(is_active, bool):
                    raise ProgramValidationError("is_active must be a boolean.")
                update_kwargs["is_active"] = is_active
        except DomainError as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        locked = self._program_repo.get_by_id(
            session,
            study_program_id,
            for_update=True,
            populate_existing=True,
        )
        if locked is None:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        if institution_id is not None and locked.institution_id != institution_id:
            raise InstitutionScopeMismatchError(
                f"Study program {study_program_id} does not belong to institution {institution_id}."
            )

        if not update_kwargs:
            return StudyProgramSummary.from_model(locked)

        try:
            updated = self._program_repo.update_fields(session, study_program_id, **update_kwargs)
        except (ConstraintViolationError, RepositoryError) as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc
        return StudyProgramSummary.from_model(updated)

    def get_effective_corpus_fingerprint(
        self,
        session: Session,
        study_program_id: uuid.UUID,
    ) -> str:
        """Derive effective SHA-256 fingerprint for a program + its parent institution."""
        program = self._program_repo.get_by_id(session, study_program_id)
        if program is None:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        institution = self._institution_repo.get_by_id(session, program.institution_id)
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {program.institution_id} was not found.")
        return compute_effective_corpus_fingerprint(
            program_fingerprint=program.corpus_fingerprint,
            institution_fingerprint=institution.corpus_fingerprint,
        )

    # ------------------------------------------------------------------
    # Applicability Management (Lock-Serialized)
    # ------------------------------------------------------------------

    def attach_regulation_to_program(
        self,
        session: Session,
        *,
        regulation_id: uuid.UUID,
        study_program_id: uuid.UUID,
        is_primary: bool = False,
        effective_from: date | None = None,
        effective_to: date | None = None,
    ) -> ApplicabilityLinkSummary:
        """Attach a regulation to a study program safely within caller transaction.

        Idempotency / conflict behavior:
        - Existing link with identical `(is_primary, effective_from, effective_to)` returns
          unchanged without creating duplicates or recomputing fingerprints.
        - Existing link with differing attributes raises `ApplicabilityConflictError`.
        """
        if not isinstance(is_primary, bool):
            raise ProgramValidationError("is_primary must be a boolean.")
        try:
            valid_from, valid_to = validate_effective_date_window(effective_from, effective_to)
        except DomainError as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        # 1. Lock parent Regulation row first to serialize all edits for this regulation.
        regulation = self._applicability_repo.lock_regulation(session, regulation_id)
        if regulation is None:
            raise RegulationNotFoundError(f"Regulation {regulation_id} was not found.")

        # 2. Lock parent Institution row and validate active state on the locked row.
        institution = self._institution_repo.get_by_id(
            session,
            regulation.institution_id,
            for_update=True,
            populate_existing=True,
        )
        if institution is None:
            raise InstitutionNotFoundError(
                f"Institution {regulation.institution_id} was not found."
            )
        if not institution.is_active:
            raise InstitutionInactiveError(f"Institution {regulation.institution_id} is inactive.")

        # 3. Lock target StudyProgram row via deterministic lock_by_ids() and validate locked row.
        locked_programs = self._program_repo.lock_by_ids(session, [study_program_id])
        if len(locked_programs) != 1:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        locked_program = locked_programs[0]
        if locked_program.institution_id != regulation.institution_id:
            raise InstitutionScopeMismatchError(
                f"Regulation {regulation_id} and study program {study_program_id} "
                "belong to different institutions."
            )
        if not locked_program.is_active:
            raise ProgramInactiveError(f"Study program {study_program_id} is inactive.")

        # 4. Check idempotent match or conflicting attributes on existing link.
        existing = self._applicability_repo.get_link(
            session,
            study_program_id=study_program_id,
            regulation_id=regulation_id,
            populate_existing=True,
        )
        if existing is not None:
            same_attrs = (
                existing.is_primary == is_primary
                and existing.effective_from == valid_from
                and existing.effective_to == valid_to
            )
            if same_attrs:
                return ApplicabilityLinkSummary.from_model(existing)
            raise ApplicabilityConflictError(
                f"Regulation {regulation_id} is already linked to program {study_program_id} "
                "with different attributes."
            )

        # 5. Validate domain applicability rules against current links while holding locks.
        existing_links = self._applicability_repo.list_links_for_regulation(session, regulation_id)
        try:
            assert_can_attach_program_link(
                scope=regulation.applicability_scope,
                existing_linked_program_ids=[lnk.study_program_id for lnk in existing_links],
                candidate_program_id=study_program_id,
                regulation_id=regulation.id,
                regulation_institution_id=regulation.institution_id,
                candidate_program_institution_id=locked_program.institution_id,
            )
        except InstitutionMismatchError as exc:
            raise InstitutionScopeMismatchError(str(exc)) from exc
        except (ApplicabilityCardinalityError, DomainError) as exc:
            raise InvalidApplicabilityCardinalityError(
                str(exc),
                error_code=exc.error_code,
            ) from exc

        link = ProgramRegulationApplicability(
            study_program_id=study_program_id,
            regulation_id=regulation_id,
            institution_id=regulation.institution_id,
            regulation_applicability_scope=regulation.applicability_scope,
            is_primary=is_primary,
            effective_from=valid_from,
            effective_to=valid_to,
        )
        try:
            created = self._applicability_repo.create(session, link)
        except DuplicateRecordError as exc:
            if exc.constraint_name == "uq_pra_single_program_specific":
                raise InvalidApplicabilityCardinalityError(
                    "program_specific regulations allow at most one linked study program."
                ) from exc
            raise DuplicateApplicabilityError(
                f"Regulation {regulation_id} is already linked to program {study_program_id}."
            ) from exc
        except (ForeignKeyViolationError, ConstraintViolationError, RepositoryError) as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        self._sync_locked_program_fingerprint(session, locked_program)
        return ApplicabilityLinkSummary.from_model(created)

    def detach_regulation_from_program(
        self,
        session: Session,
        *,
        regulation_id: uuid.UUID,
        study_program_id: uuid.UUID,
    ) -> None:
        """Detach a regulation from a program while preserving active cardinality invariants."""
        # 1. Lock parent Regulation row first.
        regulation = self._applicability_repo.lock_regulation(session, regulation_id)
        if regulation is None:
            raise RegulationNotFoundError(f"Regulation {regulation_id} was not found.")

        # 2. Verify link exists and compute remaining set.
        existing_links = self._applicability_repo.list_links_for_regulation(session, regulation_id)
        if not any(lnk.study_program_id == study_program_id for lnk in existing_links):
            raise ApplicabilityNotFoundError(
                f"Applicability link between regulation {regulation_id} and "
                f"program {study_program_id} was not found."
            )

        remaining_ids = [
            lnk.study_program_id
            for lnk in existing_links
            if lnk.study_program_id != study_program_id
        ]
        is_published = self._regulation_repo.has_current_version(session, regulation_id)

        try:
            validate_regulation_applicability(
                scope=regulation.applicability_scope,
                linked_program_ids=remaining_ids,
                is_published_or_active=is_published,
                regulation_id=regulation.id,
            )
        except ApplicabilityCardinalityError as exc:
            if is_published:
                raise PublishedRegulationCardinalityError(str(exc)) from exc
            raise InvalidApplicabilityCardinalityError(
                str(exc),
                error_code=exc.error_code,
            ) from exc
        except DomainError as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        # 3. Lock target StudyProgram before deleting link and refreshing its fingerprint.
        locked_programs = self._program_repo.lock_by_ids(session, [study_program_id])
        if len(locked_programs) != 1:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        locked_program = locked_programs[0]

        deleted = self._applicability_repo.delete_link(
            session,
            study_program_id=study_program_id,
            regulation_id=regulation_id,
        )
        if not deleted:
            raise ApplicabilityNotFoundError(
                f"Applicability link between regulation {regulation_id} and "
                f"program {study_program_id} was not found."
            )

        self._sync_locked_program_fingerprint(session, locked_program)

    def validate_regulation_for_activation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> PublicationValidationResult:
        """Lock parent Regulation and validate publication/activation cardinality rules.

        Enforces `program_specific == 1`, `shared >= 2`, and `institution_wide == 0`.
        Does not mutate `RegulationVersion.is_current` (deferred to version lifecycle stage).
        """
        regulation = self._applicability_repo.lock_regulation(session, regulation_id)
        if regulation is None:
            raise RegulationNotFoundError(f"Regulation {regulation_id} was not found.")

        linked_programs = self._applicability_repo.list_linked_programs_for_regulation(
            session,
            regulation_id,
        )
        linked_program_ids = [prog.id for prog in linked_programs]
        linked_inst_ids = [prog.institution_id for prog in linked_programs]

        try:
            evaluation = validate_regulation_applicability(
                scope=regulation.applicability_scope,
                linked_program_ids=linked_program_ids,
                is_published_or_active=True,
                regulation_id=regulation.id,
                regulation_institution_id=regulation.institution_id,
                linked_program_institution_ids=linked_inst_ids,
            )
        except InstitutionMismatchError as exc:
            raise InstitutionScopeMismatchError(str(exc)) from exc
        except ApplicabilityCardinalityError as exc:
            raise InvalidApplicabilityCardinalityError(
                str(exc),
                error_code=exc.error_code,
            ) from exc
        except DomainError as exc:
            raise ProgramValidationError(str(exc), error_code=exc.error_code) from exc

        return PublicationValidationResult(
            regulation_id=regulation.id,
            institution_id=regulation.institution_id,
            applicability_scope=evaluation.scope.value,
            linked_program_ids=evaluation.linked_program_ids,
            is_valid=True,
        )

    # ------------------------------------------------------------------
    # Applicability Retrieval (Admin vs Online Retrieval Eligibility)
    # ------------------------------------------------------------------

    def list_program_applicable_regulations_admin(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        effective_on: date | None = None,
        current_only: bool = False,
    ) -> ProgramApplicabilityScopeResult:
        """List all explicit links + institution-wide regulations for admin/catalog use."""
        if effective_on is not None and (
            isinstance(effective_on, datetime) or not isinstance(effective_on, date)
        ):
            raise ProgramValidationError("effective_on must be a date or None.")

        program = self._program_repo.get_by_id(session, study_program_id)
        if program is None:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        institution = self._institution_repo.get_by_id(session, program.institution_id)
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {program.institution_id} was not found.")

        explicit_pairs = self._applicability_repo.list_links_for_program_admin(
            session,
            study_program_id=study_program_id,
            effective_on=effective_on,
            current_only=current_only,
        )
        inst_wide = self._applicability_repo.list_institution_wide_regulations(
            session,
            program.institution_id,
            current_only=current_only,
        )
        effective_fp = compute_effective_corpus_fingerprint(
            program_fingerprint=program.corpus_fingerprint,
            institution_fingerprint=institution.corpus_fingerprint,
        )
        return ProgramApplicabilityScopeResult(
            study_program_id=program.id,
            institution_id=program.institution_id,
            program_corpus_fingerprint=program.corpus_fingerprint,
            institution_corpus_fingerprint=institution.corpus_fingerprint,
            effective_corpus_fingerprint=effective_fp,
            explicit_links=tuple(
                ProgramApplicableLinkItem(
                    link=ApplicabilityLinkSummary.from_model(lnk),
                    regulation=RegulationSummary.from_model(reg),
                )
                for lnk, reg in explicit_pairs
            ),
            institution_wide_regulations=tuple(
                RegulationSummary.from_model(reg) for reg in inst_wide
            ),
        )

    def list_online_retrievable_regulations(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        as_of_date: date,
        visibility_levels: Sequence[str] | None = None,
    ) -> list[RegulationSummary]:
        """Return eligible online regulations, optionally prefiltered by caller visibility."""
        if isinstance(as_of_date, datetime) or not isinstance(as_of_date, date):
            raise ProgramValidationError("as_of_date must be an explicit date instance.")

        program = self._program_repo.get_by_id(session, study_program_id)
        if program is None:
            raise ProgramNotFoundError(f"Study program {study_program_id} was not found.")
        institution = self._institution_repo.get_by_id(session, program.institution_id)
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {program.institution_id} was not found.")
        if not institution.is_active:
            raise InstitutionInactiveError(f"Institution {institution.id} is inactive.")
        if not program.is_active:
            raise ProgramInactiveError(f"Study program {study_program_id} is inactive.")

        regs = self._applicability_repo.list_online_retrievable_regulations(
            session,
            study_program_id=study_program_id,
            as_of_date=as_of_date,
            visibility_levels=visibility_levels,
        )
        return [RegulationSummary.from_model(reg) for reg in regs]

    # ------------------------------------------------------------------
    # Atomic In-Transaction Fingerprint Synchronization Helpers
    # ------------------------------------------------------------------

    def recalculate_program_fingerprints(
        self,
        session: Session,
        study_program_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, str]:
        """Lock `StudyProgram` rows in ascending UUID order and recompute fingerprints."""
        sorted_ids = sorted(set(study_program_ids), key=str)
        if not sorted_ids:
            return {}

        locked_programs = self._program_repo.lock_by_ids(session, sorted_ids)
        if len(locked_programs) != len(sorted_ids):
            found = {prog.id for prog in locked_programs}
            missing = next(pid for pid in sorted_ids if pid not in found)
            raise ProgramNotFoundError(f"Study program {missing} was not found.")

        updated: dict[uuid.UUID, str] = {}
        for program in locked_programs:
            updated[program.id] = self._sync_locked_program_fingerprint(session, program)
        return updated

    def recalculate_institution_fingerprint(
        self,
        session: Session,
        institution_id: uuid.UUID,
    ) -> str:
        """Lock `Institution` row and recompute `institutions.corpus_fingerprint`."""
        institution = self._institution_repo.get_by_id(
            session,
            institution_id,
            for_update=True,
            populate_existing=True,
        )
        if institution is None:
            raise InstitutionNotFoundError(f"Institution {institution_id} was not found.")

        entries = self._applicability_repo.list_institution_contributing_corpus_entries(
            session,
            institution_id,
        )
        new_fp = compute_stored_institution_corpus_fingerprint(entries)
        if new_fp != institution.corpus_fingerprint:
            self._applicability_repo.update_institution_corpus_fingerprint(
                session,
                institution_id,
                corpus_fingerprint=new_fp,
            )
        return new_fp

    def sync_fingerprints_for_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> CorpusFingerprintSyncResult:
        """Synchronize institution or linked program fingerprints for one Regulation.

        Follows the canonical lock hierarchy (`Regulation -> Institution -> sorted StudyPrograms`).
        """
        regulation = self._applicability_repo.lock_regulation(session, regulation_id)
        if regulation is None:
            raise RegulationNotFoundError(f"Regulation {regulation_id} was not found.")

        if regulation.applicability_scope == ApplicabilityScope.INSTITUTION_WIDE.value:
            inst_fp = self.recalculate_institution_fingerprint(session, regulation.institution_id)
            return CorpusFingerprintSyncResult(
                updated_institution_id=regulation.institution_id,
                institution_corpus_fingerprint=inst_fp,
                updated_program_fingerprints={},
            )

        links = self._applicability_repo.list_links_for_regulation(session, regulation_id)
        program_ids = [lnk.study_program_id for lnk in links]
        prog_fps = self.recalculate_program_fingerprints(session, program_ids)
        return CorpusFingerprintSyncResult(
            updated_institution_id=None,
            institution_corpus_fingerprint=None,
            updated_program_fingerprints=prog_fps,
        )

    def _sync_locked_program_fingerprint(
        self,
        session: Session,
        locked_program: StudyProgram,
    ) -> str:
        """Recompute and update a pre-locked program's stored fingerprint if changed."""
        entries = self._applicability_repo.list_program_contributing_corpus_entries(
            session,
            locked_program.id,
        )
        try:
            new_fp = compute_stored_program_corpus_fingerprint(entries)
        except DomainError as exc:
            raise ServiceError(str(exc), error_code=exc.error_code) from exc

        if new_fp != locked_program.corpus_fingerprint:
            self._applicability_repo.update_program_corpus_fingerprint(
                session,
                locked_program.id,
                corpus_fingerprint=new_fp,
            )
        return new_fp
