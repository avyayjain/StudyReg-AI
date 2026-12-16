"""ORM model linking study programs and regulations within the same institution."""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.domain.applicability import ApplicabilityScope, parse_applicability_scope

if TYPE_CHECKING:
    from studyreg.models.institution import Institution
    from studyreg.models.regulation import Regulation
    from studyreg.models.study_program import StudyProgram


class ProgramRegulationApplicability(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Explicit M:N link between a StudyProgram and a program_specific/shared Regulation."""

    __tablename__ = "program_regulation_applicability"
    __table_args__ = (
        UniqueConstraint(
            "study_program_id",
            "regulation_id",
            name="uq_pra_program_regulation",
        ),
        ForeignKeyConstraint(
            ["institution_id"],
            ["studyreg.institutions.id"],
            ondelete="RESTRICT",
            name="fk_pra_institution_id",
        ),
        ForeignKeyConstraint(
            ["study_program_id", "institution_id"],
            ["studyreg.study_programs.id", "studyreg.study_programs.institution_id"],
            ondelete="RESTRICT",
            name="fk_pra_program_same_institution",
        ),
        ForeignKeyConstraint(
            ["regulation_id", "institution_id", "regulation_applicability_scope"],
            [
                "studyreg.regulations.id",
                "studyreg.regulations.institution_id",
                "studyreg.regulations.applicability_scope",
            ],
            ondelete="RESTRICT",
            name="fk_pra_regulation_same_inst_scope",
        ),
        CheckConstraint(
            "regulation_applicability_scope IN ('program_specific', 'shared')",
            name="explicit_scope_allowed",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to > effective_from",
            name="valid_effective_dates",
        ),
        Index("ix_pra_study_program_id", "study_program_id"),
        Index("ix_pra_regulation_id", "regulation_id"),
        Index("ix_pra_institution_id", "institution_id"),
        Index(
            "uq_pra_single_program_specific",
            "regulation_id",
            unique=True,
            postgresql_where=text("regulation_applicability_scope = 'program_specific'"),
        ),
    )

    study_program_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    regulation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    institution_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    regulation_applicability_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)

    institution: Mapped[Institution] = relationship(
        "Institution",
        foreign_keys="[ProgramRegulationApplicability.institution_id]",
    )
    study_program: Mapped[StudyProgram] = relationship(
        "StudyProgram",
        back_populates="program_applicabilities",
        foreign_keys=(
            "[ProgramRegulationApplicability.study_program_id, "
            "ProgramRegulationApplicability.institution_id]"
        ),
        overlaps="institution",
    )
    regulation: Mapped[Regulation] = relationship(
        "Regulation",
        back_populates="program_applicabilities",
        foreign_keys=(
            "[ProgramRegulationApplicability.regulation_id, "
            "ProgramRegulationApplicability.institution_id, "
            "ProgramRegulationApplicability.regulation_applicability_scope]"
        ),
        overlaps="institution,study_program",
    )

    @validates("regulation_applicability_scope")
    def _validate_scope(self, _key: str, value: str) -> str:
        parsed = parse_applicability_scope(value)
        if parsed is ApplicabilityScope.INSTITUTION_WIDE:
            raise ValueError("institution_wide regulations cannot have explicit program links.")
        return parsed.value

    @validates("effective_to")
    def _validate_effective_to(self, _key: str, value: date | None) -> date | None:
        if value is not None and self.effective_from is not None and value <= self.effective_from:
            raise ValueError("effective_to must be strictly later than effective_from.")
        return value

    def __repr__(self) -> str:
        return (
            f"ProgramRegulationApplicability(id={self.id!r}, "
            f"study_program_id={self.study_program_id!r}, "
            f"regulation_id={self.regulation_id!r}, "
            f"scope={self.regulation_applicability_scope!r})"
        )
