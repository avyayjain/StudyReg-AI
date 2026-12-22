"""Repository for ProgramRegulationApplicability links and scoped corpus queries."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.domain.applicability import ApplicabilityScope
from studyreg.domain.fingerprints import CONTRIBUTING_PROCESSING_STATUSES, ContributingCorpusEntry
from studyreg.models import (
    Institution,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.repositories.exceptions import raise_translated_integrity_error
from studyreg.repositories.institution import InstitutionRepository
from studyreg.repositories.regulation import RegulationRepository
from studyreg.repositories.study_program import StudyProgramRepository


class ProgramApplicabilityRepository:
    """Parameterized persistence operations for `program_regulation_applicability`."""

    def __init__(
        self,
        *,
        institution_repo: InstitutionRepository | None = None,
        program_repo: StudyProgramRepository | None = None,
        regulation_repo: RegulationRepository | None = None,
    ) -> None:
        self._institution_repo = institution_repo or InstitutionRepository()
        self._program_repo = program_repo or StudyProgramRepository()
        self._regulation_repo = regulation_repo or RegulationRepository()

    def create(
        self,
        session: Session,
        link: ProgramRegulationApplicability,
    ) -> ProgramRegulationApplicability:
        """Persist a ProgramRegulationApplicability row (`flush()` only)."""
        try:
            session.add(link)
            session.flush()
            session.refresh(link)
        except IntegrityError as exc:
            raise_translated_integrity_error(
                exc,
                context="ProgramRegulationApplicability creation",
            )
        return link

    def get_link(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        regulation_id: uuid.UUID,
        for_update: bool = False,
        populate_existing: bool = False,
    ) -> ProgramRegulationApplicability | None:
        """Fetch an explicit `(study_program_id, regulation_id)` link, or None."""
        stmt = select(ProgramRegulationApplicability).where(
            ProgramRegulationApplicability.study_program_id == study_program_id,
            ProgramRegulationApplicability.regulation_id == regulation_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return session.scalar(stmt)

    def is_linked(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        regulation_id: uuid.UUID,
    ) -> bool:
        """Return True iff `regulation_id` is explicitly linked to `study_program_id`."""
        stmt = select(
            exists().where(
                ProgramRegulationApplicability.study_program_id == study_program_id,
                ProgramRegulationApplicability.regulation_id == regulation_id,
            )
        )
        return bool(session.scalar(stmt))

    def list_links_for_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> list[ProgramRegulationApplicability]:
        """List applicability links for a regulation ordered by `study_program_id ASC`."""
        stmt = (
            select(ProgramRegulationApplicability)
            .where(ProgramRegulationApplicability.regulation_id == regulation_id)
            .order_by(ProgramRegulationApplicability.study_program_id.asc())
        )
        return list(session.scalars(stmt).all())

    def list_linked_programs_for_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> list[StudyProgram]:
        """List StudyProgram records linked to `regulation_id` ordered by `StudyProgram.id ASC`."""
        stmt = (
            select(StudyProgram)
            .join(
                ProgramRegulationApplicability,
                (ProgramRegulationApplicability.study_program_id == StudyProgram.id)
                & (ProgramRegulationApplicability.institution_id == StudyProgram.institution_id),
            )
            .where(ProgramRegulationApplicability.regulation_id == regulation_id)
            .order_by(StudyProgram.id.asc())
        )
        return list(session.scalars(stmt).all())

    def count_links_for_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> int:
        """Return the count of explicit applicability links for `regulation_id`."""
        stmt = select(func.count(ProgramRegulationApplicability.id)).where(
            ProgramRegulationApplicability.regulation_id == regulation_id
        )
        return int(session.scalar(stmt) or 0)

    def delete_link(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        regulation_id: uuid.UUID,
    ) -> bool:
        """Delete an explicit applicability link; return True iff one row was deleted."""
        stmt = delete(ProgramRegulationApplicability).where(
            ProgramRegulationApplicability.study_program_id == study_program_id,
            ProgramRegulationApplicability.regulation_id == regulation_id,
        )
        try:
            result = session.execute(stmt, execution_options={"synchronize_session": False})
        except IntegrityError as exc:
            raise_translated_integrity_error(
                exc,
                context="ProgramRegulationApplicability deletion",
            )
        return result.rowcount == 1

    def lock_regulation(
        self,
        session: Session,
        regulation_id: uuid.UUID,
    ) -> Regulation | None:
        """Lock and reload the parent Regulation row via `SELECT ... FOR UPDATE`."""
        return self._regulation_repo.get_by_id(
            session,
            regulation_id,
            for_update=True,
            populate_existing=True,
        )

    def update_program_corpus_fingerprint(
        self,
        session: Session,
        study_program_id: uuid.UUID,
        *,
        corpus_fingerprint: str,
    ) -> StudyProgram:
        """Delegate `study_programs.corpus_fingerprint` update inside caller transaction."""
        return self._program_repo.update_corpus_fingerprint(
            session,
            study_program_id,
            corpus_fingerprint=corpus_fingerprint,
        )

    def update_institution_corpus_fingerprint(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        corpus_fingerprint: str,
    ) -> Institution:
        """Delegate `institutions.corpus_fingerprint` update inside caller transaction."""
        return self._institution_repo.update_corpus_fingerprint(
            session,
            institution_id,
            corpus_fingerprint=corpus_fingerprint,
        )

    def list_links_for_program_admin(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        effective_on: date | None = None,
        current_only: bool = False,
    ) -> list[tuple[ProgramRegulationApplicability, Regulation]]:
        """List explicit links + parent regulations for administrative inspection.

        By default returns all links including future-dated, expired, and draft regulations
        without a current version. Optional filters narrow by date or `is_current=True`.
        """
        stmt = (
            select(ProgramRegulationApplicability, Regulation)
            .join(
                Regulation,
                (ProgramRegulationApplicability.regulation_id == Regulation.id)
                & (ProgramRegulationApplicability.institution_id == Regulation.institution_id)
                & (
                    ProgramRegulationApplicability.regulation_applicability_scope
                    == Regulation.applicability_scope
                ),
            )
            .where(ProgramRegulationApplicability.study_program_id == study_program_id)
        )
        if effective_on is not None:
            stmt = stmt.where(
                or_(
                    ProgramRegulationApplicability.effective_from.is_(None),
                    ProgramRegulationApplicability.effective_from <= effective_on,
                ),
                or_(
                    ProgramRegulationApplicability.effective_to.is_(None),
                    ProgramRegulationApplicability.effective_to >= effective_on,
                ),
            )
        if current_only:
            stmt = stmt.where(
                exists().where(
                    RegulationVersion.regulation_id == Regulation.id,
                    RegulationVersion.is_current.is_(True),
                )
            )
        stmt = stmt.order_by(Regulation.id.asc())
        return [(row[0], row[1]) for row in session.execute(stmt).all()]

    def list_institution_wide_regulations(
        self,
        session: Session,
        institution_id: uuid.UUID,
        *,
        current_only: bool = False,
    ) -> list[Regulation]:
        """Return `institution_wide` regulations belonging to `institution_id`."""
        stmt = select(Regulation).where(
            Regulation.institution_id == institution_id,
            Regulation.applicability_scope == ApplicabilityScope.INSTITUTION_WIDE.value,
        )
        if current_only:
            stmt = stmt.where(
                exists().where(
                    RegulationVersion.regulation_id == Regulation.id,
                    RegulationVersion.is_current.is_(True),
                )
            )
        stmt = stmt.order_by(Regulation.id.asc())
        return list(session.scalars(stmt).all())

    def list_online_retrievable_regulations(
        self,
        session: Session,
        *,
        study_program_id: uuid.UUID,
        as_of_date: date,
        visibility_levels: Sequence[str] | None = None,
    ) -> list[Regulation]:
        """Return regulations eligible for online retrieval on `as_of_date`.

        Enforces:
        - Active StudyProgram (`is_active=True`) and active Institution (`is_active=True`)
        - At least one current RegulationVersion (`is_current=True`) with a committed
          retrievable SourceDocument (`processing_status IN ('completed', 'partial',
          'degraded') AND active_ingestion_job_id IS NOT NULL`)
        - Same-institution 3-way applicability (`program_specific` / `shared` links
          satisfying explicit `as_of_date` bounds, OR same-institution `institution_wide`)
        - Optional caller visibility levels are applied in SQL before rows are materialized.
        """
        contributing_doc_exists = exists().where(
            RegulationVersion.regulation_id == Regulation.id,
            RegulationVersion.is_current.is_(True),
            SourceDocument.regulation_version_id == RegulationVersion.id,
            SourceDocument.processing_status.in_(tuple(sorted(CONTRIBUTING_PROCESSING_STATUSES))),
            SourceDocument.active_ingestion_job_id.is_not(None),
        )
        explicit_link_effective = exists().where(
            ProgramRegulationApplicability.regulation_id == Regulation.id,
            ProgramRegulationApplicability.study_program_id == StudyProgram.id,
            ProgramRegulationApplicability.institution_id == StudyProgram.institution_id,
            or_(
                ProgramRegulationApplicability.effective_from.is_(None),
                ProgramRegulationApplicability.effective_from <= as_of_date,
            ),
            or_(
                ProgramRegulationApplicability.effective_to.is_(None),
                ProgramRegulationApplicability.effective_to >= as_of_date,
            ),
        )
        if visibility_levels is not None and not visibility_levels:
            return []

        stmt = (
            select(Regulation)
            .join(Institution, Institution.id == Regulation.institution_id)
            .join(StudyProgram, StudyProgram.institution_id == Institution.id)
            .where(
                StudyProgram.id == study_program_id,
                StudyProgram.is_active.is_(True),
                Institution.is_active.is_(True),
                contributing_doc_exists,
                or_(
                    Regulation.applicability_scope.in_(
                        (
                            ApplicabilityScope.PROGRAM_SPECIFIC.value,
                            ApplicabilityScope.SHARED.value,
                        )
                    )
                    & explicit_link_effective,
                    Regulation.applicability_scope == ApplicabilityScope.INSTITUTION_WIDE.value,
                ),
            )
            .order_by(Regulation.id.asc())
        )
        if visibility_levels is not None:
            stmt = stmt.where(Regulation.visibility.in_(tuple(visibility_levels)))
        return list(session.scalars(stmt).all())

    def list_program_contributing_corpus_entries(
        self,
        session: Session,
        study_program_id: uuid.UUID,
    ) -> list[ContributingCorpusEntry]:
        """Load contributing current documents for `study_programs.corpus_fingerprint`."""
        stmt = (
            select(
                Regulation.id,
                RegulationVersion.id,
                SourceDocument.id,
                SourceDocument.active_ingestion_job_id,
                SourceDocument.sha256_checksum,
                SourceDocument.language,
                SourceDocument.processing_status,
                Regulation.applicability_scope,
                Regulation.visibility,
                ProgramRegulationApplicability.is_primary,
                ProgramRegulationApplicability.effective_from,
                ProgramRegulationApplicability.effective_to,
            )
            .select_from(ProgramRegulationApplicability)
            .join(
                Regulation,
                (ProgramRegulationApplicability.regulation_id == Regulation.id)
                & (ProgramRegulationApplicability.institution_id == Regulation.institution_id)
                & (
                    ProgramRegulationApplicability.regulation_applicability_scope
                    == Regulation.applicability_scope
                ),
            )
            .join(
                RegulationVersion,
                (RegulationVersion.regulation_id == Regulation.id)
                & RegulationVersion.is_current.is_(True),
            )
            .join(
                SourceDocument,
                SourceDocument.regulation_version_id == RegulationVersion.id,
            )
            .where(
                ProgramRegulationApplicability.study_program_id == study_program_id,
                SourceDocument.processing_status.in_(
                    tuple(sorted(CONTRIBUTING_PROCESSING_STATUSES))
                ),
                SourceDocument.active_ingestion_job_id.is_not(None),
            )
            .order_by(Regulation.id.asc(), RegulationVersion.id.asc(), SourceDocument.id.asc())
        )
        entries: list[ContributingCorpusEntry] = []
        for row in session.execute(stmt).all():
            assert row[3] is not None
            entries.append(
                ContributingCorpusEntry(
                    regulation_id=row[0],
                    regulation_version_id=row[1],
                    source_document_id=row[2],
                    active_ingestion_job_id=row[3],
                    sha256_checksum=row[4],
                    language=row[5],
                    processing_status=row[6],
                    applicability_scope=row[7],
                    visibility=row[8],
                    include_applicability_fields=True,
                    is_primary=bool(row[9]),
                    effective_from=row[10],
                    effective_to=row[11],
                )
            )
        return entries

    def list_institution_contributing_corpus_entries(
        self,
        session: Session,
        institution_id: uuid.UUID,
    ) -> list[ContributingCorpusEntry]:
        """Load contributing current documents for `institutions.corpus_fingerprint`."""
        stmt = (
            select(
                Regulation.id,
                RegulationVersion.id,
                SourceDocument.id,
                SourceDocument.active_ingestion_job_id,
                SourceDocument.sha256_checksum,
                SourceDocument.language,
                SourceDocument.processing_status,
                Regulation.applicability_scope,
                Regulation.visibility,
            )
            .select_from(Regulation)
            .join(
                RegulationVersion,
                (RegulationVersion.regulation_id == Regulation.id)
                & RegulationVersion.is_current.is_(True),
            )
            .join(
                SourceDocument,
                SourceDocument.regulation_version_id == RegulationVersion.id,
            )
            .where(
                Regulation.institution_id == institution_id,
                Regulation.applicability_scope == ApplicabilityScope.INSTITUTION_WIDE.value,
                SourceDocument.processing_status.in_(
                    tuple(sorted(CONTRIBUTING_PROCESSING_STATUSES))
                ),
                SourceDocument.active_ingestion_job_id.is_not(None),
            )
            .order_by(Regulation.id.asc(), RegulationVersion.id.asc(), SourceDocument.id.asc())
        )
        entries: list[ContributingCorpusEntry] = []
        for row in session.execute(stmt).all():
            assert row[3] is not None
            entries.append(
                ContributingCorpusEntry(
                    regulation_id=row[0],
                    regulation_version_id=row[1],
                    source_document_id=row[2],
                    active_ingestion_job_id=row[3],
                    sha256_checksum=row[4],
                    language=row[5],
                    processing_status=row[6],
                    applicability_scope=row[7],
                    visibility=row[8],
                    include_applicability_fields=False,
                )
            )
        return entries
