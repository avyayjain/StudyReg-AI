"""Live PostgreSQL integration and multi-session concurrency tests for Phase 1D-B."""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.orm import Session

from studyreg.db.session import create_db_engine, create_session_factory
from studyreg.domain import (
    EMPTY_CORPUS_FINGERPRINT,
    ApplicabilityScope,
    RegulationVisibility,
    compute_effective_corpus_fingerprint,
)
from studyreg.models import (
    DocumentType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    Institution,
    ProcessingStatus,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.repositories import (
    ForeignKeyViolationError,
    InstitutionRepository,
    ProgramApplicabilityRepository,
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
    PublishedRegulationCardinalityError,
)

pytestmark = pytest.mark.integration


def _seed_contributing_regulation(
    session: Session,
    *,
    institution_id: uuid.UUID,
    title: str,
    scope: ApplicabilityScope,
    visibility: RegulationVisibility = RegulationVisibility.PROGRAM_MEMBERS,
    is_current: bool = True,
    with_committed_doc: bool = True,
    processing_status: ProcessingStatus = ProcessingStatus.COMPLETED,
    sha_char: str = "a",
    suffix: str,
) -> tuple[Regulation, RegulationVersion | None, SourceDocument | None, IngestionJob | None]:
    reg = Regulation(
        id=uuid.uuid4(),
        institution_id=institution_id,
        title=title,
        applicability_scope=scope.value,
        visibility=visibility.value,
    )
    session.add(reg)
    session.flush()

    if not with_committed_doc and not is_current:
        return reg, None, None, None

    ver = RegulationVersion(
        id=uuid.uuid4(),
        regulation_id=reg.id,
        version_label=f"v-{suffix}",
        valid_from=date(2025, 1, 1),
        is_current=is_current,
    )
    session.add(ver)
    session.flush()

    if not with_committed_doc:
        return reg, ver, None, None

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    doc = SourceDocument(
        id=doc_id,
        regulation_version_id=ver.id,
        language="de",
        document_type=DocumentType.ORIGINAL.value,
        original_filename=f"{suffix}.pdf",
        storage_key=f"documents/{ver.id}/{doc_id}.pdf",
        sha256_checksum=sha_char * 64,
        page_count=5,
        processing_status=processing_status.value,
    )
    session.add(doc)
    session.flush()

    now = datetime.now(UTC)
    job = IngestionJob(
        id=job_id,
        source_document_id=doc.id,
        job_type=IngestionJobType.INITIAL_INGESTION.value,
        attempt_number=1,
        status=IngestionJobStatus.COMPLETED.value,
        started_at=now,
        completed_at=now,
    )
    session.add(job)
    session.flush()

    doc.active_ingestion_job_id = job.id
    doc.last_committed_status = (
        ProcessingStatus.PARTIAL.value
        if processing_status == ProcessingStatus.PARTIAL
        else ProcessingStatus.COMPLETED.value
    )
    doc.active_preview_generation = job.id.hex
    session.flush()
    return reg, ver, doc, job


def _cleanup_institutions(session: Session, institution_ids: list[uuid.UUID]) -> None:
    """Delete test fixtures cleanly in reverse FK order respecting ON DELETE RESTRICT."""
    if not institution_ids:
        return
    reg_ids_subq = session.query(Regulation.id).filter(
        Regulation.institution_id.in_(institution_ids)
    )
    ver_ids_subq = session.query(RegulationVersion.id).filter(
        RegulationVersion.regulation_id.in_(reg_ids_subq)
    )
    doc_ids_subq = session.query(SourceDocument.id).filter(
        SourceDocument.regulation_version_id.in_(ver_ids_subq)
    )

    session.execute(
        update(SourceDocument)
        .where(SourceDocument.id.in_(doc_ids_subq))
        .values(
            active_ingestion_job_id=None,
            last_committed_status=None,
            active_preview_generation=None,
        )
    )
    session.execute(delete(IngestionJob).where(IngestionJob.source_document_id.in_(doc_ids_subq)))
    session.execute(delete(SourceDocument).where(SourceDocument.id.in_(doc_ids_subq)))
    session.execute(delete(RegulationVersion).where(RegulationVersion.id.in_(ver_ids_subq)))
    session.execute(
        delete(ProgramRegulationApplicability).where(
            ProgramRegulationApplicability.institution_id.in_(institution_ids)
        )
    )
    session.execute(delete(Regulation).where(Regulation.institution_id.in_(institution_ids)))
    session.execute(delete(StudyProgram).where(StudyProgram.institution_id.in_(institution_ids)))
    session.execute(delete(Institution).where(Institution.id.in_(institution_ids)))


def test_program_creation_scoping_and_repository_boundaries_postgres() -> None:
    """Verify multi-program creation, institution validation, duplicate codes, and FK guard."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            suffix = uuid.uuid4().hex[:8]
            inst_repo = InstitutionRepository()
            prog_repo = StudyProgramRepository()
            app_repo = ProgramApplicabilityRepository()
            service = ProgramAdminService()

            inst_a = inst_repo.create(
                session,
                Institution(id=uuid.uuid4(), name=f"HTW-{suffix}", is_active=True),
            )
            inst_b = inst_repo.create(
                session,
                Institution(id=uuid.uuid4(), name=f"Other-{suffix}", is_active=True),
            )
            inst_inactive = inst_repo.create(
                session,
                Institution(id=uuid.uuid4(), name=f"Inactive-{suffix}", is_active=False),
            )

            # Onboard MPMD, MBS, and an arbitrary 3rd program preserving case & Unicode.
            mpmd = service.create_program(
                session,
                institution_id=inst_a.id,
                program_code=f"  MPMD-{suffix} ",
                title="Project Management & Data Science",
                degree_type="M.Sc.",
                default_language="en",
            )
            mbs = service.create_program(
                session,
                institution_id=inst_a.id,
                program_code=f"MBS-{suffix}",
                title="Master Business Systems",
                degree_type="M.Sc.",
            )
            third = service.create_program(
                session,
                institution_id=inst_b.id,
                program_code=f"  MPMD-{suffix}-Ü ",
                title="Third Program",
                degree_type="B.Sc.",
            )
            assert mpmd.program_code == f"MPMD-{suffix}"
            assert mpmd.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT
            assert mbs.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT
            assert third.program_code == f"MPMD-{suffix}-Ü"

            # Same program_code allowed in another institution.
            cross_same = service.create_program(
                session,
                institution_id=inst_b.id,
                program_code=mpmd.program_code,
                title="Same Code Inst B",
                degree_type="M.Sc.",
            )
            assert cross_same.institution_id == inst_b.id
            assert prog_repo.exists_in_institution(
                session,
                study_program_id=mpmd.id,
                institution_id=inst_a.id,
            )
            assert not prog_repo.exists_in_institution(
                session,
                study_program_id=mpmd.id,
                institution_id=inst_b.id,
            )
            assert len(prog_repo.list_by_institution(session, inst_a.id, active_only=True)) == 2

            # Missing / inactive institution rejected; duplicate code within institution rejected.
            with pytest.raises(InstitutionNotFoundError):
                service.create_program(
                    session,
                    institution_id=uuid.uuid4(),
                    program_code="NEW",
                    title="Missing Inst",
                    degree_type="B.Sc.",
                )
            with pytest.raises(InstitutionInactiveError):
                service.create_program(
                    session,
                    institution_id=inst_inactive.id,
                    program_code="NEW",
                    title="Inactive Inst",
                    degree_type="B.Sc.",
                )

            with pytest.raises(DuplicateProgramCodeError), session.begin_nested():
                service.create_program(
                    session,
                    institution_id=inst_a.id,
                    program_code=mpmd.program_code,
                    title="Duplicate",
                    degree_type="M.Sc.",
                )

            # Metadata update preserves corpus_fingerprint; cross-institution get raises mismatch.
            updated = service.update_program(
                session,
                mpmd.id,
                institution_id=inst_a.id,
                title="Updated Title",
                faculty="FB 4",
            )
            assert updated.title == "Updated Title"
            assert updated.faculty == "FB 4"
            assert updated.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT

            with pytest.raises(InstitutionScopeMismatchError):
                service.get_program(session, mpmd.id, institution_id=inst_b.id)

            # Repository alone also cannot create cross-institution links (DB composite FK guard).
            reg_b, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_b.id,
                title="Reg Inst B",
                scope=ApplicabilityScope.SHARED,
                is_current=False,
                with_committed_doc=False,
                suffix=f"rb-{suffix}",
            )
            with pytest.raises(ForeignKeyViolationError), session.begin_nested():
                app_repo.create(
                    session,
                    ProgramRegulationApplicability(
                        study_program_id=mpmd.id,
                        regulation_id=reg_b.id,
                        institution_id=inst_a.id,
                        regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                    ),
                )

            session.rollback()
    finally:
        engine.dispose()


def test_applicability_cardinality_lifecycle_fingerprints_and_retrieval_postgres() -> None:
    """Verify cardinality, draft/active removal, fingerprints, date scope, and rollback."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            suffix = uuid.uuid4().hex[:8]
            inst_repo = InstitutionRepository()
            reg_repo = RegulationRepository()
            service = ProgramAdminService()

            inst_a = inst_repo.create(
                session,
                Institution(id=uuid.uuid4(), name=f"InstA-{suffix}", is_active=True),
            )
            inst_b = inst_repo.create(
                session,
                Institution(id=uuid.uuid4(), name=f"InstB-{suffix}", is_active=True),
            )

            prog_a1 = service.create_program(
                session,
                institution_id=inst_a.id,
                program_code="MPMD",
                title="MPMD",
                degree_type="M.Sc.",
            )
            prog_a2 = service.create_program(
                session,
                institution_id=inst_a.id,
                program_code="MBS",
                title="MBS",
                degree_type="M.Sc.",
            )
            prog_a3 = service.create_program(
                session,
                institution_id=inst_a.id,
                program_code="UNRELATED",
                title="Unrelated",
                degree_type="B.Sc.",
            )
            prog_b1 = service.create_program(
                session,
                institution_id=inst_b.id,
                program_code="EXT",
                title="External Inst",
                degree_type="M.Sc.",
            )

            # Seed regulations:
            # 1) Draft program_specific (no version yet)
            reg_ps_draft, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_a.id,
                title="Draft FPO",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=False,
                with_committed_doc=False,
                suffix=f"psd-{suffix}",
            )
            # 2) Published current program_specific with committed doc
            reg_ps_live, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_a.id,
                title="Live FPO",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=True,
                with_committed_doc=True,
                sha_char="b",
                suffix=f"psl-{suffix}",
            )
            # 3) Published shared with committed doc (needs >=2 links)
            reg_shared_live, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_a.id,
                title="Live Shared Handbook",
                scope=ApplicabilityScope.SHARED,
                is_current=True,
                with_committed_doc=True,
                sha_char="c",
                suffix=f"shl-{suffix}",
            )
            # 4) Historical NON-current regulation with committed doc (must NOT protect removal
            #    as published/active and must NOT contribute to stored fingerprint).
            reg_hist_only, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_a.id,
                title="Historical Non-Current",
                scope=ApplicabilityScope.SHARED,
                is_current=False,
                with_committed_doc=True,
                sha_char="d",
                suffix=f"hist-{suffix}",
            )
            # 5) Institution-wide regulation with committed doc on Inst A
            reg_iw_a, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_a.id,
                title="InstA APO",
                scope=ApplicabilityScope.INSTITUTION_WIDE,
                is_current=True,
                with_committed_doc=True,
                sha_char="e",
                suffix=f"iwa-{suffix}",
            )
            # 6) Other institution's institution-wide regulation (must never touch Inst A)
            reg_iw_b, _, _, _ = _seed_contributing_regulation(
                session,
                institution_id=inst_b.id,
                title="InstB APO",
                scope=ApplicabilityScope.INSTITUTION_WIDE,
                is_current=True,
                with_committed_doc=True,
                sha_char="f",
                suffix=f"iwb-{suffix}",
            )

            # A. Draft attach leaves corpus_fingerprint unchanged & draft removal works!
            service.attach_regulation_to_program(
                session,
                regulation_id=reg_ps_draft.id,
                study_program_id=prog_a1.id,
                is_primary=True,
            )
            assert service.get_program(session, prog_a1.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
            service.detach_regulation_from_program(
                session,
                regulation_id=reg_ps_draft.id,
                study_program_id=prog_a1.id,
            )

            # Validate publication cardinality rejects unlinked program_specific and <2 shared.
            with pytest.raises(InvalidApplicabilityCardinalityError):
                service.validate_regulation_for_activation(session, reg_ps_draft.id)
            with pytest.raises(InvalidApplicabilityCardinalityError):
                service.validate_regulation_for_activation(session, reg_shared_live.id)

            # B. Live program_specific attach:
            # - updates prog_a1 fingerprint
            # - rejects 2nd program link
            # - rejects cross-institution link
            # - rejects differing-attribute conflict; permits exact idempotent retry
            # - passes publication validation (==1)
            # - rejects removal when published (is_current=True)
            link_ps = service.attach_regulation_to_program(
                session,
                regulation_id=reg_ps_live.id,
                study_program_id=prog_a1.id,
                is_primary=True,
                effective_from=date(2026, 4, 1),
            )
            fp_after_ps = service.get_program(session, prog_a1.id).corpus_fingerprint
            assert fp_after_ps != EMPTY_CORPUS_FINGERPRINT
            assert service.get_program(session, prog_a3.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )

            idempotent_ps = service.attach_regulation_to_program(
                session,
                regulation_id=reg_ps_live.id,
                study_program_id=prog_a1.id,
                is_primary=True,
                effective_from=date(2026, 4, 1),
            )
            assert idempotent_ps.id == link_ps.id

            with pytest.raises(ApplicabilityConflictError):
                service.attach_regulation_to_program(
                    session,
                    regulation_id=reg_ps_live.id,
                    study_program_id=prog_a1.id,
                    is_primary=False,
                    effective_from=date(2026, 4, 1),
                )

            with pytest.raises(InvalidApplicabilityCardinalityError):
                service.attach_regulation_to_program(
                    session,
                    regulation_id=reg_ps_live.id,
                    study_program_id=prog_a2.id,
                )

            with pytest.raises(InstitutionScopeMismatchError):
                service.attach_regulation_to_program(
                    session,
                    regulation_id=reg_ps_live.id,
                    study_program_id=prog_b1.id,
                )

            pub_ps = service.validate_regulation_for_activation(session, reg_ps_live.id)
            assert pub_ps.is_valid is True
            assert pub_ps.linked_program_ids == (prog_a1.id,)

            with pytest.raises(PublishedRegulationCardinalityError):
                service.detach_regulation_from_program(
                    session,
                    regulation_id=reg_ps_live.id,
                    study_program_id=prog_a1.id,
                )

            # C. Live shared attach (prog_a1 future-dated link + prog_a2 active date link):
            # Future-dated link STILL updates prog_a1.corpus_fingerprint because reg is current!
            service.attach_regulation_to_program(
                session,
                regulation_id=reg_shared_live.id,
                study_program_id=prog_a1.id,
                effective_from=date(2027, 1, 1),
            )
            with pytest.raises(InvalidApplicabilityCardinalityError):
                service.validate_regulation_for_activation(session, reg_shared_live.id)

            service.attach_regulation_to_program(
                session,
                regulation_id=reg_shared_live.id,
                study_program_id=prog_a2.id,
                effective_from=date(2026, 1, 1),
            )
            assert service.validate_regulation_for_activation(session, reg_shared_live.id).is_valid
            assert service.get_program(session, prog_a1.id).corpus_fingerprint != fp_after_ps
            assert service.get_program(session, prog_a2.id).corpus_fingerprint != (
                EMPTY_CORPUS_FINGERPRINT
            )
            # Removing one link from 2-link published shared fails cleanly.
            with pytest.raises(PublishedRegulationCardinalityError):
                service.detach_regulation_from_program(
                    session,
                    regulation_id=reg_shared_live.id,
                    study_program_id=prog_a2.id,
                )

            # Historical non-current version with committed doc does NOT contribute or lock detach.
            service.attach_regulation_to_program(
                session,
                regulation_id=reg_hist_only.id,
                study_program_id=prog_a3.id,
            )
            assert service.get_program(session, prog_a3.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
            service.detach_regulation_from_program(
                session,
                regulation_id=reg_hist_only.id,
                study_program_id=prog_a3.id,
            )

            # D. institution_wide zero-link rules & institution fingerprint propagation:
            with pytest.raises(InvalidApplicabilityCardinalityError):
                service.attach_regulation_to_program(
                    session,
                    regulation_id=reg_iw_a.id,
                    study_program_id=prog_a1.id,
                )
            assert service.validate_regulation_for_activation(session, reg_iw_a.id).is_valid

            eff_before_iw = service.get_effective_corpus_fingerprint(session, prog_a3.id)
            sync_iw = service.sync_fingerprints_for_regulation(session, reg_iw_a.id)
            assert sync_iw.updated_institution_id == inst_a.id
            assert sync_iw.institution_corpus_fingerprint is not None
            assert sync_iw.institution_corpus_fingerprint != EMPTY_CORPUS_FINGERPRINT

            eff_after_iw = service.get_effective_corpus_fingerprint(session, prog_a3.id)
            assert eff_after_iw == compute_effective_corpus_fingerprint(
                program_fingerprint=EMPTY_CORPUS_FINGERPRINT,
                institution_fingerprint=sync_iw.institution_corpus_fingerprint,
            )
            assert eff_after_iw != eff_before_iw
            # Inst B's fingerprint stays isolated and untouched.
            assert inst_repo.get_by_id_or_raise(session, inst_b.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
            _ = reg_repo  # verified via service

            # E. Admin listing vs Online retrieval on explicit as_of_date:
            admin_scope = service.list_program_applicable_regulations_admin(session, prog_a1.id)
            assert {item.regulation.id for item in admin_scope.explicit_links} == {
                reg_ps_live.id,
                reg_shared_live.id,
            }
            assert {r.id for r in admin_scope.institution_wide_regulations} == {reg_iw_a.id}

            # On 2026-06-01, reg_shared_live (effective_from=2027-01-01 on prog_a1) is excluded!
            online_2026 = service.list_online_retrievable_regulations(
                session,
                study_program_id=prog_a1.id,
                as_of_date=date(2026, 6, 1),
            )
            assert {r.id for r in online_2026} == {reg_ps_live.id, reg_iw_a.id}
            assert reg_iw_b.id not in {r.id for r in online_2026}

            # Visibility levels are applied in SQL before regulation rows are returned.
            online_public_only = service.list_online_retrievable_regulations(
                session,
                study_program_id=prog_a1.id,
                as_of_date=date(2026, 6, 1),
                visibility_levels=("public",),
            )
            assert online_public_only == []
            online_members_only = service.list_online_retrievable_regulations(
                session,
                study_program_id=prog_a1.id,
                as_of_date=date(2026, 6, 1),
                visibility_levels=("program_members",),
            )
            assert {r.id for r in online_members_only} == {reg_ps_live.id, reg_iw_a.id}

            # On 2027-02-01, reg_shared_live enters prog_a1 retrieval cleanly!
            online_2027 = service.list_online_retrievable_regulations(
                session,
                study_program_id=prog_a1.id,
                as_of_date=date(2027, 2, 1),
            )
            assert {r.id for r in online_2027} == {
                reg_ps_live.id,
                reg_shared_live.id,
                reg_iw_a.id,
            }

            # Unrelated change / rollback leaves no persisted state or fingerprint mutation.
            prog_b1_fp_before = service.get_program(session, prog_b1.id).corpus_fingerprint
            assert prog_b1_fp_before == EMPTY_CORPUS_FINGERPRINT
            session.rollback()

            # Verify rollback cleared everything.
            assert inst_repo.get_by_id(session, inst_a.id) is None
    finally:
        engine.dispose()


def test_rollback_preserves_fingerprints_and_reverts_applicability_postgres() -> None:
    """Caller-controlled rollback restores original applicability links and fingerprints."""
    engine = create_db_engine()
    factory = create_session_factory(engine)
    inst_id = uuid.uuid4()
    service = ProgramAdminService()

    try:
        with factory() as setup_session:
            suffix = uuid.uuid4().hex[:8]
            inst = Institution(id=inst_id, name=f"RollbackUni-{suffix}", is_active=True)
            setup_session.add(inst)
            setup_session.flush()
            prog = service.create_program(
                setup_session,
                institution_id=inst_id,
                program_code=f"RB-{suffix}",
                title="Rollback Program",
                degree_type="M.Sc.",
            )
            reg, _, _, _ = _seed_contributing_regulation(
                setup_session,
                institution_id=inst_id,
                title="Rollback Reg",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=True,
                with_committed_doc=True,
                sha_char="9",
                suffix=f"rb-{suffix}",
            )
            setup_session.commit()

        with factory() as tx_session:
            service.attach_regulation_to_program(
                tx_session,
                regulation_id=reg.id,
                study_program_id=prog.id,
                is_primary=True,
            )
            assert service.get_program(tx_session, prog.id).corpus_fingerprint != (
                EMPTY_CORPUS_FINGERPRINT
            )
            tx_session.rollback()

        with factory() as verify_session:
            assert service.get_program(verify_session, prog.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
            assert (
                ProgramApplicabilityRepository().count_links_for_regulation(
                    verify_session,
                    reg.id,
                )
                == 0
            )
    finally:
        with factory() as cleanup_session:
            _cleanup_institutions(cleanup_session, [inst_id])
            cleanup_session.commit()
        engine.dispose()


def test_concurrency_program_specific_shared_publication_and_fingerprints_postgres() -> None:
    """Real multi-session concurrency checks across 4 PostgreSQL race scenarios."""
    engine = create_db_engine()
    factory = create_session_factory(engine)
    inst_id = uuid.uuid4()
    service = ProgramAdminService()

    try:
        suffix = uuid.uuid4().hex[:8]
        with factory() as setup:
            inst = Institution(id=inst_id, name=f"ConcurUni-{suffix}", is_active=True)
            setup.add(inst)
            setup.flush()

            prog1 = service.create_program(
                setup,
                institution_id=inst_id,
                program_code=f"P1-{suffix}",
                title="Program One",
                degree_type="M.Sc.",
            )
            prog2 = service.create_program(
                setup,
                institution_id=inst_id,
                program_code=f"P2-{suffix}",
                title="Program Two",
                degree_type="M.Sc.",
            )

            reg_ps, _, _, _ = _seed_contributing_regulation(
                setup,
                institution_id=inst_id,
                title="Concurrent PS",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=True,
                with_committed_doc=True,
                sha_char="1",
                suffix=f"cps-{suffix}",
            )
            reg_shared, _, _, _ = _seed_contributing_regulation(
                setup,
                institution_id=inst_id,
                title="Concurrent Shared",
                scope=ApplicabilityScope.SHARED,
                is_current=True,
                with_committed_doc=True,
                sha_char="2",
                suffix=f"csh-{suffix}",
            )
            reg_race_pub, _, _, _ = _seed_contributing_regulation(
                setup,
                institution_id=inst_id,
                title="Publish vs Detach",
                scope=ApplicabilityScope.SHARED,
                is_current=False,
                with_committed_doc=False,
                suffix=f"cpub-{suffix}",
            )
            service.attach_regulation_to_program(
                setup,
                regulation_id=reg_race_pub.id,
                study_program_id=prog1.id,
            )
            service.attach_regulation_to_program(
                setup,
                regulation_id=reg_race_pub.id,
                study_program_id=prog2.id,
            )
            setup.commit()

        # ------------------------------------------------------------------
        # Concurrency 1: Two separate sessions race to attach different programs
        # to the SAME program_specific regulation.
        # ------------------------------------------------------------------
        barrier_1 = threading.Barrier(2)

        def _attach_ps_worker(target_prog_id: uuid.UUID) -> str:
            with factory() as sess:
                barrier_1.wait(timeout=10)
                try:
                    service.attach_regulation_to_program(
                        sess,
                        regulation_id=reg_ps.id,
                        study_program_id=target_prog_id,
                        is_primary=True,
                    )
                    sess.commit()
                    return "attached"
                except InvalidApplicabilityCardinalityError:
                    sess.rollback()
                    return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_attach_ps_worker, prog1.id)
            f2 = pool.submit(_attach_ps_worker, prog2.id)
            outcomes_1 = [f1.result(timeout=20), f2.result(timeout=20)]

        assert sorted(outcomes_1) == ["attached", "rejected"]
        with factory() as check1:
            assert (
                ProgramApplicabilityRepository().count_links_for_regulation(check1, reg_ps.id) == 1
            )

        # ------------------------------------------------------------------
        # Concurrency 2: Two separate sessions concurrently attach prog1 and prog2
        # to a shared regulation; both serialize cleanly and update both fingerprints.
        # ------------------------------------------------------------------
        barrier_2 = threading.Barrier(2)

        def _attach_shared_worker(target_prog_id: uuid.UUID) -> uuid.UUID:
            with factory() as sess:
                barrier_2.wait(timeout=10)
                res = service.attach_regulation_to_program(
                    sess,
                    regulation_id=reg_shared.id,
                    study_program_id=target_prog_id,
                )
                sess.commit()
                return res.study_program_id

        with ThreadPoolExecutor(max_workers=2) as pool:
            s1 = pool.submit(_attach_shared_worker, prog1.id)
            s2 = pool.submit(_attach_shared_worker, prog2.id)
            linked = {s1.result(timeout=20), s2.result(timeout=20)}

        assert linked == {prog1.id, prog2.id}
        with factory() as check2:
            assert (
                ProgramApplicabilityRepository().count_links_for_regulation(
                    check2,
                    reg_shared.id,
                )
                == 2
            )
            assert service.get_program(check2, prog1.id).corpus_fingerprint != (
                EMPTY_CORPUS_FINGERPRINT
            )
            assert service.get_program(check2, prog2.id).corpus_fingerprint != (
                EMPTY_CORPUS_FINGERPRINT
            )

        # ------------------------------------------------------------------
        # Concurrency 3: Detach holds Regulation FOR UPDATE while publication
        # validation races from another session; validation blocks until detach
        # commits and must then observe 1 link remaining and reject activation.
        # ------------------------------------------------------------------
        detach_locked = threading.Event()

        def _detach_slow_worker() -> None:
            with factory() as sess:
                service.detach_regulation_from_program(
                    sess,
                    regulation_id=reg_race_pub.id,
                    study_program_id=prog2.id,
                )
                detach_locked.set()
                time.sleep(0.25)
                sess.commit()

        def _validate_pub_worker() -> str:
            assert detach_locked.wait(timeout=10)
            with factory() as sess:
                try:
                    service.validate_regulation_for_activation(sess, reg_race_pub.id)
                    sess.commit()
                    return "valid"
                except InvalidApplicabilityCardinalityError:
                    sess.rollback()
                    return "invalid"

        with ThreadPoolExecutor(max_workers=2) as pool:
            fd = pool.submit(_detach_slow_worker)
            fv = pool.submit(_validate_pub_worker)
            fd.result(timeout=20)
            assert fv.result(timeout=20) == "invalid"

        # ------------------------------------------------------------------
        # Concurrency 4: Overlapping multi-program fingerprint recalculations in
        # opposite caller orders serialize deadlock-free via ascending ID locks.
        # ------------------------------------------------------------------
        barrier_4 = threading.Barrier(2)

        def _recalc_worker(ordered_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
            with factory() as sess:
                barrier_4.wait(timeout=10)
                fps = service.recalculate_program_fingerprints(sess, ordered_ids)
                sess.commit()
                return fps

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(_recalc_worker, [prog1.id, prog2.id])
            r2 = pool.submit(_recalc_worker, [prog2.id, prog1.id])
            fps_1 = r1.result(timeout=20)
            fps_2 = r2.result(timeout=20)

        assert fps_1 == fps_2
        with factory() as check4:
            assert service.get_program(check4, prog1.id).corpus_fingerprint == fps_1[prog1.id]
            assert service.get_program(check4, prog2.id).corpus_fingerprint == fps_1[prog2.id]
    finally:
        with factory() as cleanup:
            _cleanup_institutions(cleanup, [inst_id])
            cleanup.commit()
        engine.dispose()


def _wait_until_pid_blocked_on_lock(
    session: Session,
    blocked_pid: int,
    *,
    timeout_seconds: float = 5.0,
) -> None:
    """Poll PostgreSQL pg_locks until `blocked_pid` is actively waiting on an ungranted lock."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        is_waiting = session.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = :pid AND NOT granted)"),
            {"pid": blocked_pid},
        )
        if is_waiting:
            return
        time.sleep(0.01)
    raise AssertionError(f"PostgreSQL backend pid {blocked_pid} did not block on row lock.")


def test_concurrency_program_deactivation_blocks_attach_postgres() -> None:
    """Concurrent StudyProgram deactivation forces attach to re-validate locked inactive row."""
    engine = create_db_engine()
    factory = create_session_factory(engine)
    inst_id = uuid.uuid4()
    service = ProgramAdminService()

    try:
        suffix = uuid.uuid4().hex[:8]
        with factory() as setup:
            inst = Institution(id=inst_id, name=f"ProgDeactUni-{suffix}", is_active=True)
            setup.add(inst)
            setup.flush()
            prog = service.create_program(
                setup,
                institution_id=inst_id,
                program_code=f"DEACT-{suffix}",
                title="Deactivating Program",
                degree_type="M.Sc.",
            )
            reg, _, _, _ = _seed_contributing_regulation(
                setup,
                institution_id=inst_id,
                title="Active Reg",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=True,
                with_committed_doc=True,
                sha_char="7",
                suffix=f"pd-{suffix}",
            )
            setup.commit()

        prog_locked = threading.Event()
        attach_pid_ready = threading.Event()
        pid_box: list[int] = []

        def _deactivate_program_worker() -> None:
            with factory() as sess_a:
                locked_prog = StudyProgramRepository().get_by_id_or_raise(
                    sess_a,
                    prog.id,
                    for_update=True,
                )
                locked_prog.is_active = False
                sess_a.flush()
                prog_locked.set()
                assert attach_pid_ready.wait(timeout=10)
                _wait_until_pid_blocked_on_lock(sess_a, pid_box[0])
                sess_a.commit()

        def _attach_worker() -> str:
            assert prog_locked.wait(timeout=10)
            with factory() as sess_b:
                b_pid = int(sess_b.scalar(text("SELECT pg_backend_pid()")) or 0)
                assert b_pid > 0
                pid_box.append(b_pid)
                attach_pid_ready.set()
                try:
                    service.attach_regulation_to_program(
                        sess_b,
                        regulation_id=reg.id,
                        study_program_id=prog.id,
                        is_primary=True,
                    )
                    sess_b.commit()
                    return "attached"
                except ProgramInactiveError:
                    sess_b.rollback()
                    return "program_inactive"

        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(_deactivate_program_worker)
            fb = pool.submit(_attach_worker)
            fa.result(timeout=20)
            assert fb.result(timeout=20) == "program_inactive"

        with factory() as verify:
            assert ProgramApplicabilityRepository().count_links_for_regulation(verify, reg.id) == 0
            assert service.get_program(verify, prog.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
            assert service.get_program(verify, prog.id).is_active is False
    finally:
        with factory() as cleanup:
            _cleanup_institutions(cleanup, [inst_id])
            cleanup.commit()
        engine.dispose()


def test_concurrency_institution_deactivation_blocks_create_and_attach_postgres() -> None:
    """Concurrent Institution deactivation blocks create_program and attach deterministically."""
    engine = create_db_engine()
    factory = create_session_factory(engine)
    inst_create_id = uuid.uuid4()
    inst_attach_id = uuid.uuid4()
    service = ProgramAdminService()

    try:
        suffix = uuid.uuid4().hex[:8]
        with factory() as setup:
            inst_c = Institution(
                id=inst_create_id, name=f"InstCreateDeact-{suffix}", is_active=True
            )
            inst_a = Institution(
                id=inst_attach_id, name=f"InstAttachDeact-{suffix}", is_active=True
            )
            setup.add_all([inst_c, inst_a])
            setup.flush()
            prog = service.create_program(
                setup,
                institution_id=inst_attach_id,
                program_code=f"IA-{suffix}",
                title="Program On Inst A",
                degree_type="M.Sc.",
            )
            reg, _, _, _ = _seed_contributing_regulation(
                setup,
                institution_id=inst_attach_id,
                title="Reg On Inst A",
                scope=ApplicabilityScope.PROGRAM_SPECIFIC,
                is_current=True,
                with_committed_doc=True,
                sha_char="8",
                suffix=f"ia-{suffix}",
            )
            setup.commit()

        # Part A: Concurrent Institution deactivation vs create_program()
        inst_c_locked = threading.Event()
        create_pid_ready = threading.Event()
        create_pid_box: list[int] = []

        def _deactivate_inst_c() -> None:
            with factory() as sess_a:
                locked = InstitutionRepository().get_by_id_or_raise(
                    sess_a,
                    inst_create_id,
                    for_update=True,
                )
                locked.is_active = False
                sess_a.flush()
                inst_c_locked.set()
                assert create_pid_ready.wait(timeout=10)
                _wait_until_pid_blocked_on_lock(sess_a, create_pid_box[0])
                sess_a.commit()

        def _create_program_worker() -> str:
            assert inst_c_locked.wait(timeout=10)
            with factory() as sess_b:
                b_pid = int(sess_b.scalar(text("SELECT pg_backend_pid()")) or 0)
                assert b_pid > 0
                create_pid_box.append(b_pid)
                create_pid_ready.set()
                try:
                    service.create_program(
                        sess_b,
                        institution_id=inst_create_id,
                        program_code=f"BLOCKED-{suffix}",
                        title="Should Reject",
                        degree_type="B.Sc.",
                    )
                    sess_b.commit()
                    return "created"
                except InstitutionInactiveError:
                    sess_b.rollback()
                    return "institution_inactive"

        with ThreadPoolExecutor(max_workers=2) as pool:
            fc_deact = pool.submit(_deactivate_inst_c)
            fc_create = pool.submit(_create_program_worker)
            fc_deact.result(timeout=20)
            assert fc_create.result(timeout=20) == "institution_inactive"

        with factory() as verify_c:
            assert (
                StudyProgramRepository().get_by_institution_and_code(
                    verify_c,
                    inst_create_id,
                    f"BLOCKED-{suffix}",
                )
                is None
            )

        # Part B: Concurrent Institution deactivation vs attach_regulation_to_program()
        inst_a_locked = threading.Event()
        attach_pid_ready = threading.Event()
        attach_pid_box: list[int] = []

        def _deactivate_inst_a() -> None:
            with factory() as sess_a:
                locked = InstitutionRepository().get_by_id_or_raise(
                    sess_a,
                    inst_attach_id,
                    for_update=True,
                )
                locked.is_active = False
                sess_a.flush()
                inst_a_locked.set()
                assert attach_pid_ready.wait(timeout=10)
                _wait_until_pid_blocked_on_lock(sess_a, attach_pid_box[0])
                sess_a.commit()

        def _attach_worker() -> str:
            assert inst_a_locked.wait(timeout=10)
            with factory() as sess_b:
                b_pid = int(sess_b.scalar(text("SELECT pg_backend_pid()")) or 0)
                assert b_pid > 0
                attach_pid_box.append(b_pid)
                attach_pid_ready.set()
                try:
                    service.attach_regulation_to_program(
                        sess_b,
                        regulation_id=reg.id,
                        study_program_id=prog.id,
                        is_primary=True,
                    )
                    sess_b.commit()
                    return "attached"
                except InstitutionInactiveError:
                    sess_b.rollback()
                    return "institution_inactive"

        with ThreadPoolExecutor(max_workers=2) as pool:
            fa_deact = pool.submit(_deactivate_inst_a)
            fa_attach = pool.submit(_attach_worker)
            fa_deact.result(timeout=20)
            assert fa_attach.result(timeout=20) == "institution_inactive"

        with factory() as verify_a:
            assert (
                ProgramApplicabilityRepository().count_links_for_regulation(verify_a, reg.id) == 0
            )
            assert service.get_program(verify_a, prog.id).corpus_fingerprint == (
                EMPTY_CORPUS_FINGERPRINT
            )
    finally:
        with factory() as cleanup:
            _cleanup_institutions(cleanup, [inst_create_id, inst_attach_id])
            cleanup.commit()
        engine.dispose()
