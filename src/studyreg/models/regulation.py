"""ORM model for top-level university study and examination regulations."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.domain.applicability import (
    ApplicabilityScope,
    RegulationVisibility,
    parse_applicability_scope,
    parse_regulation_visibility,
)

if TYPE_CHECKING:
    from studyreg.models.institution import Institution
    from studyreg.models.program_regulation_applicability import ProgramRegulationApplicability
    from studyreg.models.regulation_version import RegulationVersion


class Regulation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical identity of a university regulation across all historical versions."""

    __tablename__ = "regulations"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "institution_id",
            "applicability_scope",
            name="uq_regulations_id_inst_scope",
        ),
        CheckConstraint("char_length(btrim(title)) BETWEEN 1 AND 500", name="title_non_empty"),
        CheckConstraint(
            "applicability_scope IN ('program_specific', 'shared', 'institution_wide')",
            name="applicability_scope_valid",
        ),
        CheckConstraint(
            "visibility IN ('public', 'program_members', 'staff_only', 'admin_only')",
            name="visibility_valid",
        ),
        Index("ix_regulations_institution_id", "institution_id"),
        Index("ix_regulations_institution_scope", "institution_id", "applicability_scope"),
        Index("ix_regulations_regulation_code", "regulation_code"),
        Index("ix_regulations_title", "title"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.institutions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    regulation_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    applicability_scope: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ApplicabilityScope.PROGRAM_SPECIFIC.value,
        server_default=text("'program_specific'"),
    )
    visibility: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RegulationVisibility.PROGRAM_MEMBERS.value,
        server_default=text("'program_members'"),
    )

    institution_ref: Mapped[Institution] = relationship(
        "Institution",
        back_populates="regulations",
    )
    versions: Mapped[list[RegulationVersion]] = relationship(
        "RegulationVersion",
        back_populates="regulation",
        passive_deletes=True,
    )
    program_applicabilities: Mapped[list[ProgramRegulationApplicability]] = relationship(
        "ProgramRegulationApplicability",
        back_populates="regulation",
        foreign_keys=(
            "[ProgramRegulationApplicability.regulation_id, "
            "ProgramRegulationApplicability.institution_id, "
            "ProgramRegulationApplicability.regulation_applicability_scope]"
        ),
        overlaps="institution,study_program",
        passive_deletes=True,
    )

    @validates("title")
    def _validate_required_text(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("title must be a non-empty string.")
        return value.strip()

    @validates("applicability_scope")
    def _validate_applicability_scope(self, _key: str, value: str) -> str:
        return parse_applicability_scope(value).value

    @validates("visibility")
    def _validate_visibility(self, _key: str, value: str) -> str:
        return parse_regulation_visibility(value).value

    def __repr__(self) -> str:
        return (
            f"Regulation(id={self.id!r}, institution_id={self.institution_id!r}, "
            f"title={self.title!r}, scope={self.applicability_scope!r})"
        )
