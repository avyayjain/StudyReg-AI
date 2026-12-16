"""Unit tests for Phase 1D-B domain rules, repositories, and ProgramAdminService."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pytest
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from sqlalchemy.exc import IntegrityError

from studyreg.domain import (
    EMPTY_CORPUS_FINGERPRINT,
    ApplicabilityScope,
    ContributingCorpusEntry,
    DomainValidationError,
    RegulationVisibility,
    compute_effective_corpus_fingerprint,
    compute_stored_corpus_fingerprint,
    compute_stored_institution_corpus_fingerprint,
    compute_stored_program_corpus_fingerprint,
    is_effective_on,
    validate_degree_type,
    validate_effective_date_window,
    validate_faculty,
    validate_program_code,
    validate_program_language,
    validate_program_title,
)
from studyreg.models import (
    Institution,
    ProcessingStatus,
    ProgramRegulationApplicability,
    Regulation,
    StudyProgram,
)
from studyreg.repositories import (
    DuplicateRecordError,
    ForeignKeyViolationError,
    InstitutionRepository,
    ProgramApplicabilityRepository,
    RecordNotFoundError,
    RegulationRepository,
    StudyProgramRepository,
)
from studyreg.services import (
    ApplicabilityConflictError,
    DuplicateProgramCodeError,
    InstitutionInactiveError,
    InstitutionNotFoundError,
    InstitutionScopeMismatchError,
    InvalidApplicabilityCardinalityError,
    ProgramAdminService,
    ProgramInactiveError,
    ProgramNotFoundError,
    ProgramValidationError,
    PublishedRegulationCardinalityError,
    RegulationNotFoundError,
)

pytestmark = pytest.mark.unit


def _make_entry(
    *,
    reg_id: uuid.UUID | None = None,
    ver_id: uuid.UUID | None = None,
    doc_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    sha256: str = "a" * 64,
    language: str = "de",
    status: str = "completed",
    scope: ApplicabilityScope = ApplicabilityScope.SHARED,
    visibility: RegulationVisibility = RegulationVisibility.PROGRAM_MEMBERS,
    include_applicability_fields: bool = True,
    is_primary: bool | None = False,
    effective_from: date | None = None,
    effective_to: date | None = None,
) -> ContributingCorpusEntry:
    return ContributingCorpusEntry(
        regulation_id=reg_id or uuid.uuid4(),
        regulation_version_id=ver_id or uuid.uuid4(),
        source_document_id=doc_id or uuid.uuid4(),
        active_ingestion_job_id=job_id or uuid.uuid4(),
        sha256_checksum=sha256,
        language=language,
        processing_status=status,
        applicability_scope=scope,
        visibility=visibility,
        include_applicability_fields=include_applicability_fields,
        is_primary=is_primary,
        effective_from=effective_from,
        effective_to=effective_to,
    )


def test_program_domain_validators_preserve_case_and_unicode() -> None:
    """program_code keeps trimmed case and valid Unicode; other fields enforce bounds."""
    assert validate_program_code("  MPMD-SoSe_Ü1  ") == "MPMD-SoSe_Ü1"
    assert validate_program_code("mbs") == "mbs"
    for bad_code in ("", "   ", "x" * 101, 42, None):
        with pytest.raises(DomainValidationError, match="program_code"):
            validate_program_code(bad_code)

    assert validate_program_title("  M.Sc. Project Management & Data Science ") == (
        "M.Sc. Project Management & Data Science"
    )
    assert validate_degree_type(" M.Sc. ") == "M.Sc."
    assert validate_faculty(None) is None
    assert validate_faculty("  FB 4  ") == "FB 4"
    assert validate_program_language(" DE ") == "de"
    with pytest.raises(DomainValidationError):
        validate_program_language("fr")

    d1, d2 = date(2026, 1, 1), date(2026, 12, 31)
    assert validate_effective_date_window(d1, d2) == (d1, d2)
    with pytest.raises(DomainValidationError):
        validate_effective_date_window(d2, d1)
    with pytest.raises(DomainValidationError):
        validate_effective_date_window(d1, d1)
    with pytest.raises(DomainValidationError):
        validate_effective_date_window(datetime.now(UTC), None)  # type: ignore[arg-type]

    assert is_effective_on(effective_from=d1, effective_to=d2, as_of_date=d1) is True
    assert is_effective_on(effective_from=d1, effective_to=d2, as_of_date=d2) is True
    assert (
        is_effective_on(effective_from=d1, effective_to=d2, as_of_date=date(2025, 12, 31)) is False
    )
    assert is_effective_on(effective_from=d1, effective_to=d2, as_of_date=date(2027, 1, 1)) is False


def test_stored_and_effective_corpus_fingerprint_canonical_determinism() -> None:
    """Stored fingerprints hash canonical schema_version=1 JSON or EMPTY_CORPUS_FINGERPRINT."""
    assert compute_stored_corpus_fingerprint([]) == EMPTY_CORPUS_FINGERPRINT
    assert compute_stored_program_corpus_fingerprint([]) == EMPTY_CORPUS_FINGERPRINT
    assert compute_stored_institution_corpus_fingerprint([]) == EMPTY_CORPUS_FINGERPRINT

    e1 = _make_entry(
        reg_id=uuid.UUID("20000000-0000-0000-0000-000000000001"),
        ver_id=uuid.UUID("30000000-0000-0000-0000-000000000001"),
        doc_id=uuid.UUID("40000000-0000-0000-0000-000000000001"),
        job_id=uuid.UUID("50000000-0000-0000-0000-000000000001"),
        is_primary=True,
        effective_from=date(2026, 4, 1),
    )
    e2 = _make_entry(
        reg_id=uuid.UUID("10000000-0000-0000-0000-000000000001"),
        ver_id=uuid.UUID("30000000-0000-0000-0000-000000000002"),
        doc_id=uuid.UUID("40000000-0000-0000-0000-000000000002"),
        job_id=uuid.UUID("50000000-0000-0000-0000-000000000002"),
        scope=ApplicabilityScope.PROGRAM_SPECIFIC,
        status=ProcessingStatus.DEGRADED,
        is_primary=False,
    )

    # Order-independent sorting by (regulation_id, regulation_version_id, source_document_id).
    fp_a = compute_stored_program_corpus_fingerprint([e1, e2])
    fp_b = compute_stored_program_corpus_fingerprint([e2, e1])
    assert fp_a == fp_b
    assert len(fp_a) == 64

    # Relevant changes alter digest: version/checksum/date/visibility.
    e1_new_date = _make_entry(
        reg_id=e1.regulation_id,
        ver_id=e1.regulation_version_id,
        doc_id=e1.source_document_id,
        job_id=e1.active_ingestion_job_id,
        is_primary=True,
        effective_from=date(2026, 10, 1),
    )
    assert compute_stored_program_corpus_fingerprint([e1_new_date, e2]) != fp_a

    # Institution-wide entries forbid applicability link fields.
    iw = _make_entry(
        scope=ApplicabilityScope.INSTITUTION_WIDE,
        include_applicability_fields=False,
        is_primary=None,
    )
    inst_fp = compute_stored_institution_corpus_fingerprint([iw])
    assert inst_fp != EMPTY_CORPUS_FINGERPRINT
    with pytest.raises(DomainValidationError):
        compute_stored_program_corpus_fingerprint([iw])
    with pytest.raises(DomainValidationError):
        compute_stored_institution_corpus_fingerprint([e1])

    # Effective fingerprint combines both stored digests deterministically.
    eff_1 = compute_effective_corpus_fingerprint(
        program_fingerprint=fp_a,
        institution_fingerprint=EMPTY_CORPUS_FINGERPRINT,
    )
    eff_2 = compute_effective_corpus_fingerprint(
        program_fingerprint=fp_a,
        institution_fingerprint=inst_fp,
    )
    assert eff_1 != eff_2


def test_phase1d_b_repositories_never_commit_or_rollback_and_translate_errors() -> None:
    """Repositories use caller session flush/execute only and sort lock IDs deterministically."""
    session = MagicMock()
    session.scalar.return_value = None
    session.scalars.return_value.all.return_value = []

    inst_repo = InstitutionRepository()
    prog_repo = StudyProgramRepository()
    reg_repo = RegulationRepository()
    app_repo = ProgramApplicabilityRepository(
        institution_repo=inst_repo,
        program_repo=prog_repo,
        regulation_repo=reg_repo,
    )

    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    assert inst_repo.get_by_id(session, inst_id) is None
    assert prog_repo.get_by_id(session, prog_id) is None
    assert reg_repo.get_by_id(session, uuid.uuid4()) is None
    assert app_repo.count_links_for_regulation(session, uuid.uuid4()) == 0
    assert prog_repo.lock_by_ids(session, []) == []

    # Create flushes without committing or rolling back.
    inst = Institution(id=inst_id, name="HTW Berlin")
    inst_repo.create(session, inst)
    session.add.assert_called_once_with(inst)
    session.flush.assert_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()

    with pytest.raises(RecordNotFoundError):
        prog_repo.get_by_id_or_raise(session, prog_id)

    # Duplicate constraint translates cleanly.
    dup_session = MagicMock()
    dup_session.flush.side_effect = IntegrityError("INSERT", {}, UniqueViolation("dup"))
    with pytest.raises(DuplicateRecordError):
        prog_repo.create(
            dup_session,
            StudyProgram(
                id=prog_id,
                institution_id=inst_id,
                program_code="MPMD",
                title="Test",
                degree_type="M.Sc.",
            ),
        )
    dup_session.commit.assert_not_called()

    # Cross-institution FK error translates cleanly.
    fk_session = MagicMock()
    fk_session.flush.side_effect = IntegrityError("INSERT", {}, ForeignKeyViolation("fk"))
    with pytest.raises(ForeignKeyViolationError):
        app_repo.create(
            fk_session,
            ProgramRegulationApplicability(
                study_program_id=prog_id,
                regulation_id=uuid.uuid4(),
                institution_id=inst_id,
                regulation_applicability_scope=ApplicabilityScope.SHARED.value,
            ),
        )


def test_program_admin_service_creation_validation_and_duplicate_handling() -> None:
    """Service validates domain inputs, inactive/missing institution, and duplicate codes."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    active_inst = Institution(
        id=inst_id,
        name="Uni A",
        is_active=True,
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
    )
    active_inst.created_at = now
    active_inst.updated_at = now

    inst_repo = MagicMock(spec=InstitutionRepository)
    prog_repo = MagicMock(spec=StudyProgramRepository)
    service = ProgramAdminService(institution_repo=inst_repo, program_repo=prog_repo)
    session = MagicMock()

    # Invalid program code raises ProgramValidationError before DB calls.
    with pytest.raises(ProgramValidationError):
        service.create_program(
            session,
            institution_id=inst_id,
            program_code="   ",
            title="Test",
            degree_type="M.Sc.",
        )

    # Missing institution
    inst_repo.get_by_id.return_value = None
    with pytest.raises(InstitutionNotFoundError):
        service.create_program(
            session,
            institution_id=inst_id,
            program_code="MPMD",
            title="Test",
            degree_type="M.Sc.",
        )

    # Inactive institution
    inactive_inst = Institution(id=inst_id, name="Old", is_active=False)
    inst_repo.get_by_id.return_value = inactive_inst
    with pytest.raises(InstitutionInactiveError):
        service.create_program(
            session,
            institution_id=inst_id,
            program_code="MPMD",
            title="Test",
            degree_type="M.Sc.",
        )

    # Duplicate code translates cleanly without extra SQL after DuplicateRecordError.
    inst_repo.get_by_id.return_value = active_inst
    prog_repo.create.side_effect = DuplicateRecordError(
        "dup",
        constraint_name="uq_study_programs_institution_code",
    )
    with pytest.raises(DuplicateProgramCodeError):
        service.create_program(
            session,
            institution_id=inst_id,
            program_code="MPMD",
            title="Master PM",
            degree_type="M.Sc.",
        )
    assert prog_repo.create.call_count == 1
    session.commit.assert_not_called()

    # update_program preserves corpus_fingerprint and validates institution scope.
    prog_repo.get_by_id.return_value = StudyProgram(
        id=uuid.uuid4(),
        institution_id=inst_id,
        program_code="MPMD",
        title="Old",
        degree_type="M.Sc.",
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
        is_active=True,
    )
    with pytest.raises(InstitutionScopeMismatchError):
        service.update_program(
            session,
            uuid.uuid4(),
            institution_id=uuid.uuid4(),
            title="New",
        )


def test_program_admin_service_attach_idempotency_conflict_and_cardinality() -> None:
    """Service enforces idempotency, conflict error, institution scope, and cardinality."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    other_inst_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    prog_id = uuid.uuid4()

    inst = Institution(
        id=inst_id,
        name="Uni",
        is_active=True,
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
    )
    prog = StudyProgram(
        id=prog_id,
        institution_id=inst_id,
        program_code="MBS",
        title="Business",
        degree_type="M.Sc.",
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
        is_active=True,
    )
    reg_shared = Regulation(
        id=reg_id,
        institution_id=inst_id,
        title="Shared Handbook",
        applicability_scope=ApplicabilityScope.SHARED.value,
        visibility=RegulationVisibility.PUBLIC.value,
    )

    inst_repo = MagicMock(spec=InstitutionRepository)
    prog_repo = MagicMock(spec=StudyProgramRepository)
    reg_repo = MagicMock(spec=RegulationRepository)
    app_repo = MagicMock(spec=ProgramApplicabilityRepository)
    service = ProgramAdminService(
        institution_repo=inst_repo,
        program_repo=prog_repo,
        regulation_repo=reg_repo,
        applicability_repo=app_repo,
    )
    session = MagicMock()

    # Missing regulation / inactive program / cross-institution mismatch
    app_repo.lock_regulation.return_value = None
    with pytest.raises(RegulationNotFoundError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
        )

    app_repo.lock_regulation.return_value = reg_shared
    inst_repo.get_by_id.return_value = inst
    prog_repo.lock_by_ids.return_value = []
    with pytest.raises(ProgramNotFoundError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
        )
    inst_repo.get_by_id.assert_called_with(
        session,
        inst_id,
        for_update=True,
        populate_existing=True,
    )
    prog_repo.get_by_id.assert_not_called()

    prog_repo.lock_by_ids.return_value = [
        StudyProgram(
            id=prog_id,
            institution_id=other_inst_id,
            program_code="X",
            title="Other",
            degree_type="B.Sc.",
            corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
            is_active=True,
        )
    ]
    with pytest.raises(InstitutionScopeMismatchError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
        )

    prog_repo.lock_by_ids.return_value = [
        StudyProgram(
            id=prog_id,
            institution_id=inst_id,
            program_code="MBS",
            title="Inactive",
            degree_type="M.Sc.",
            corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
            is_active=False,
        )
    ]
    with pytest.raises(ProgramInactiveError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
        )

    # Idempotent match vs differing-attribute conflict
    prog_repo.lock_by_ids.return_value = [prog]
    existing_link = ProgramRegulationApplicability(
        id=uuid.uuid4(),
        study_program_id=prog_id,
        regulation_id=reg_id,
        institution_id=inst_id,
        regulation_applicability_scope=ApplicabilityScope.SHARED.value,
        is_primary=True,
        effective_from=date(2026, 1, 1),
        effective_to=None,
    )
    existing_link.created_at = now
    existing_link.updated_at = now
    app_repo.get_link.return_value = existing_link

    res = service.attach_regulation_to_program(
        session,
        regulation_id=reg_id,
        study_program_id=prog_id,
        is_primary=True,
        effective_from=date(2026, 1, 1),
        effective_to=None,
    )
    assert res.id == existing_link.id
    app_repo.create.assert_not_called()
    app_repo.update_program_corpus_fingerprint.assert_not_called()

    with pytest.raises(ApplicabilityConflictError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
            is_primary=False,
            effective_from=date(2026, 1, 1),
        )
    app_repo.create.assert_not_called()

    # institution_wide rejects explicit links
    app_repo.get_link.return_value = None
    app_repo.list_links_for_regulation.return_value = []
    app_repo.lock_regulation.return_value = Regulation(
        id=reg_id,
        institution_id=inst_id,
        title="APO",
        applicability_scope=ApplicabilityScope.INSTITUTION_WIDE.value,
        visibility=RegulationVisibility.PUBLIC.value,
    )
    with pytest.raises(InvalidApplicabilityCardinalityError):
        service.attach_regulation_to_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog_id,
        )


def test_program_admin_service_detach_publication_and_retrieval_guards() -> None:
    """Service protects published cardinality on detach and requires explicit as_of_date."""
    inst_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    prog1, prog2 = uuid.uuid4(), uuid.uuid4()

    reg_shared = Regulation(
        id=reg_id,
        institution_id=inst_id,
        title="Shared",
        applicability_scope=ApplicabilityScope.SHARED.value,
        visibility=RegulationVisibility.PUBLIC.value,
    )

    inst_repo = MagicMock(spec=InstitutionRepository)
    prog_repo = MagicMock(spec=StudyProgramRepository)
    reg_repo = MagicMock(spec=RegulationRepository)
    app_repo = MagicMock(spec=ProgramApplicabilityRepository)
    service = ProgramAdminService(
        institution_repo=inst_repo,
        program_repo=prog_repo,
        regulation_repo=reg_repo,
        applicability_repo=app_repo,
    )
    session = MagicMock()

    app_repo.lock_regulation.return_value = reg_shared
    app_repo.list_links_for_regulation.return_value = [
        ProgramRegulationApplicability(
            study_program_id=prog1,
            regulation_id=reg_id,
            institution_id=inst_id,
            regulation_applicability_scope=ApplicabilityScope.SHARED.value,
        ),
        ProgramRegulationApplicability(
            study_program_id=prog2,
            regulation_id=reg_id,
            institution_id=inst_id,
            regulation_applicability_scope=ApplicabilityScope.SHARED.value,
        ),
    ]
    reg_repo.has_current_version.return_value = True

    with pytest.raises(PublishedRegulationCardinalityError):
        service.detach_regulation_from_program(
            session,
            regulation_id=reg_id,
            study_program_id=prog2,
        )
    app_repo.delete_link.assert_not_called()

    # Draft regulation (has_current_version=False) allows detach cleanly.
    reg_repo.has_current_version.return_value = False
    locked_p2 = StudyProgram(
        id=prog2,
        institution_id=inst_id,
        program_code="P2",
        title="P2",
        degree_type="B.Sc.",
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
        is_active=True,
    )
    prog_repo.lock_by_ids.return_value = [locked_p2]
    app_repo.delete_link.return_value = True
    app_repo.list_program_contributing_corpus_entries.return_value = []

    service.detach_regulation_from_program(
        session,
        regulation_id=reg_id,
        study_program_id=prog2,
    )
    app_repo.delete_link.assert_called_once()
    # Empty contributing set leaves EMPTY_CORPUS_FINGERPRINT unchanged without UPDATE.
    app_repo.update_program_corpus_fingerprint.assert_not_called()

    # Publication validation checks minimum cardinality while holding parent lock.
    app_repo.list_linked_programs_for_regulation.return_value = [locked_p2]
    with pytest.raises(InvalidApplicabilityCardinalityError):
        service.validate_regulation_for_activation(session, reg_id)

    # Online retrieval requires explicit date (rejects datetime).
    with pytest.raises(ProgramValidationError, match="as_of_date"):
        service.list_online_retrievable_regulations(
            session,
            study_program_id=prog1,
            as_of_date=datetime.now(UTC),  # type: ignore[arg-type]
        )


def test_create_program_and_attach_enforce_strict_lock_order_without_unlocked_reads() -> None:
    """Verify exact FOR UPDATE lock acquisition order and zero preliminary unlocked reads."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    reg_id = uuid.uuid4()

    events: list[str] = []
    inst = Institution(
        id=inst_id,
        name="HTW",
        is_active=True,
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
    )
    prog = StudyProgram(
        id=prog_id,
        institution_id=inst_id,
        program_code="MPMD",
        title="MPMD",
        degree_type="M.Sc.",
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
        is_active=True,
    )
    prog.created_at = now
    prog.updated_at = now
    reg = Regulation(
        id=reg_id,
        institution_id=inst_id,
        title="FPO",
        applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
        visibility=RegulationVisibility.PUBLIC.value,
    )

    inst_repo = MagicMock(spec=InstitutionRepository)
    prog_repo = MagicMock(spec=StudyProgramRepository)
    reg_repo = MagicMock(spec=RegulationRepository)
    app_repo = MagicMock(spec=ProgramApplicabilityRepository)

    def _get_inst(
        _s: object,
        _id: uuid.UUID,
        *,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> Institution:
        events.append(f"inst:{for_update}:{populate_existing}")
        return inst

    def _lock_reg(_s: object, _id: uuid.UUID) -> Regulation:
        events.append("reg:for_update")
        return reg

    def _lock_progs(_s: object, _ids: list[uuid.UUID]) -> list[StudyProgram]:
        events.append("prog:lock_by_ids")
        return [prog]

    def _create_prog(_s: object, p: StudyProgram) -> StudyProgram:
        p.id = prog_id
        p.created_at = now
        p.updated_at = now
        events.append("prog:create")
        return p

    def _create_link(
        _s: object, lnk: ProgramRegulationApplicability
    ) -> ProgramRegulationApplicability:
        lnk.id = uuid.uuid4()
        lnk.created_at = now
        lnk.updated_at = now
        events.append("link:create")
        return lnk

    inst_repo.get_by_id.side_effect = _get_inst
    prog_repo.create.side_effect = _create_prog
    prog_repo.lock_by_ids.side_effect = _lock_progs
    app_repo.lock_regulation.side_effect = _lock_reg
    app_repo.get_link.return_value = None
    app_repo.list_links_for_regulation.return_value = []
    app_repo.create.side_effect = _create_link
    app_repo.list_program_contributing_corpus_entries.return_value = []

    service = ProgramAdminService(
        institution_repo=inst_repo,
        program_repo=prog_repo,
        regulation_repo=reg_repo,
        applicability_repo=app_repo,
    )
    session = MagicMock()

    service.create_program(
        session,
        institution_id=inst_id,
        program_code="MPMD",
        title="MPMD",
        degree_type="M.Sc.",
    )
    assert events == ["inst:True:True", "prog:create"]

    events.clear()
    service.attach_regulation_to_program(
        session,
        regulation_id=reg_id,
        study_program_id=prog_id,
        is_primary=True,
    )
    assert events == [
        "reg:for_update",
        "inst:True:True",
        "prog:lock_by_ids",
        "link:create",
    ]
    prog_repo.get_by_id.assert_not_called()
