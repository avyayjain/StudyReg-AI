"""ORM model for institutional ownership and institution-wide corpus fingerprints."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, String, UniqueConstraint, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from studyreg.domain.fingerprints import EMPTY_CORPUS_FINGERPRINT, validate_corpus_fingerprint

if TYPE_CHECKING:
    from studyreg.models.regulation import Regulation
    from studyreg.models.study_program import StudyProgram


class Institution(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Authoritative higher-education institution isolating programs and regulations."""

    __tablename__ = "institutions"
    __table_args__ = (
        UniqueConstraint("name", name="uq_institutions_name"),
        CheckConstraint("char_length(btrim(name)) BETWEEN 1 AND 255", name="name_non_empty"),
        CheckConstraint(
            "corpus_fingerprint ~ '^[0-9a-f]{64}$'",
            name="corpus_fingerprint_sha256_hex",
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    corpus_fingerprint: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=EMPTY_CORPUS_FINGERPRINT,
        server_default=text(f"'{EMPTY_CORPUS_FINGERPRINT}'"),
    )

    study_programs: Mapped[list[StudyProgram]] = relationship(
        "StudyProgram",
        back_populates="institution",
        passive_deletes=True,
    )
    regulations: Mapped[list[Regulation]] = relationship(
        "Regulation",
        back_populates="institution_ref",
        passive_deletes=True,
    )

    @validates("name")
    def _validate_name(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name must be a non-empty string.")
        cleaned = value.strip()
        if len(cleaned) > 255:
            raise ValueError("name must not exceed 255 characters.")
        return cleaned

    @validates("corpus_fingerprint")
    def _validate_corpus_fingerprint(self, _key: str, value: str) -> str:
        return validate_corpus_fingerprint(value, label="corpus_fingerprint")

    def __repr__(self) -> str:
        return f"Institution(id={self.id!r}, name={self.name!r}, is_active={self.is_active!r})"
