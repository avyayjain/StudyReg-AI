"""ORM model for university study programs within an institution."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.domain.fingerprints import EMPTY_CORPUS_FINGERPRINT, validate_corpus_fingerprint
from studyreg.models.enums import SUPPORTED_LANGUAGES

if TYPE_CHECKING:
    from studyreg.models.institution import Institution
    from studyreg.models.program_regulation_applicability import ProgramRegulationApplicability
    from studyreg.models.user_program_membership import UserProgramMembership


class StudyProgram(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """First-class academic degree or certificate program scoped to an Institution."""

    __tablename__ = "study_programs"
    __table_args__ = (
        UniqueConstraint(
            "institution_id",
            "program_code",
            name="uq_study_programs_institution_code",
        ),
        UniqueConstraint("id", "institution_id", name="uq_study_programs_id_institution"),
        CheckConstraint(
            "char_length(btrim(program_code)) BETWEEN 1 AND 100",
            name="program_code_non_empty",
        ),
        CheckConstraint("char_length(btrim(title)) BETWEEN 1 AND 500", name="title_non_empty"),
        CheckConstraint(
            "char_length(btrim(degree_type)) BETWEEN 1 AND 64",
            name="degree_type_non_empty",
        ),
        CheckConstraint(
            "faculty IS NULL OR char_length(btrim(faculty)) BETWEEN 1 AND 255",
            name="faculty_non_empty",
        ),
        CheckConstraint(
            "default_language IN ("
            f"{', '.join(repr(lang) for lang in sorted(SUPPORTED_LANGUAGES))})",
            name="default_language_valid",
        ),
        CheckConstraint(
            "corpus_fingerprint ~ '^[0-9a-f]{64}$'",
            name="corpus_fingerprint_sha256_hex",
        ),
        Index("ix_study_programs_institution_id", "institution_id"),
        Index("ix_study_programs_institution_active", "institution_id", "is_active"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.institutions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    program_code: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    degree_type: Mapped[str] = mapped_column(String(64), nullable=False)
    faculty: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_language: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="de",
        server_default=text("'de'"),
    )
    corpus_fingerprint: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=EMPTY_CORPUS_FINGERPRINT,
        server_default=text(f"'{EMPTY_CORPUS_FINGERPRINT}'"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    institution: Mapped[Institution] = relationship(
        "Institution",
        back_populates="study_programs",
    )
    program_applicabilities: Mapped[list[ProgramRegulationApplicability]] = relationship(
        "ProgramRegulationApplicability",
        back_populates="study_program",
        foreign_keys=(
            "[ProgramRegulationApplicability.study_program_id, "
            "ProgramRegulationApplicability.institution_id]"
        ),
        overlaps="institution,program_applicabilities,regulation",
        passive_deletes=True,
    )
    memberships: Mapped[list[UserProgramMembership]] = relationship(
        "UserProgramMembership",
        back_populates="study_program",
        passive_deletes=True,
    )

    @validates("program_code", "title", "degree_type")
    def _validate_required_strings(self, key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string.")
        return value.strip()

    @validates("faculty")
    def _validate_faculty(self, _key: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("faculty must be None or a non-empty string.")
        cleaned = value.strip()
        if len(cleaned) > 255:
            raise ValueError("faculty must not exceed 255 characters.")
        return cleaned

    @validates("default_language")
    def _validate_language(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or value.strip().lower() not in SUPPORTED_LANGUAGES:
            raise ValueError(f"Unsupported default_language: {value!r}.")
        return value.strip().lower()

    @validates("corpus_fingerprint")
    def _validate_corpus_fingerprint(self, _key: str, value: str) -> str:
        return validate_corpus_fingerprint(value, label="corpus_fingerprint")

    def __repr__(self) -> str:
        return (
            f"StudyProgram(id={self.id!r}, institution_id={self.institution_id!r}, "
            f"program_code={self.program_code!r}, is_active={self.is_active!r})"
        )
