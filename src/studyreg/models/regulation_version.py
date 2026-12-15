"""ORM model for immutable, dated versions of a regulation."""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from studyreg.models.regulation import Regulation
    from studyreg.models.source_document import SourceDocument
    from studyreg.models.upload_intent import UploadIntent


class RegulationVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A specific historical or current version of a Regulation (e.g., PO 2022)."""

    __tablename__ = "regulation_versions"
    __table_args__ = (
        UniqueConstraint("id", "regulation_id", name="uq_regulation_versions_id_regulation_id"),
        UniqueConstraint(
            "regulation_id",
            "version_label",
            name="uq_regulation_versions_reg_id_label",
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_to > valid_from",
            name="valid_date_order",
        ),
        Index("ix_regulation_versions_regulation_id", "regulation_id"),
        Index("ix_regulation_versions_reg_id_valid_from", "regulation_id", "valid_from"),
        Index(
            "uq_regulation_versions_single_current",
            "regulation_id",
            unique=True,
            postgresql_where=text("is_current IS TRUE"),
        ),
    )

    regulation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    version_label: Mapped[str] = mapped_column(String(100), nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    publication_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )

    regulation: Mapped[Regulation] = relationship(
        "Regulation",
        back_populates="versions",
    )
    source_documents: Mapped[list[SourceDocument]] = relationship(
        "SourceDocument",
        back_populates="regulation_version",
        passive_deletes=True,
    )
    upload_intents: Mapped[list[UploadIntent]] = relationship(
        "UploadIntent",
        back_populates="regulation_version",
        passive_deletes=True,
    )

    @validates("version_label")
    def _validate_version_label(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("version_label must be a non-empty string.")
        return value.strip()

    @validates("valid_from")
    def _validate_valid_from(self, _key: str, value: date) -> date:
        if self.valid_to is not None and self.valid_to <= value:
            raise ValueError("valid_to must be strictly later than valid_from.")
        return value

    @validates("valid_to")
    def _validate_valid_to(self, _key: str, value: date | None) -> date | None:
        if value is not None and self.valid_from is not None and value <= self.valid_from:
            raise ValueError("valid_to must be strictly later than valid_from.")
        return value

    def __repr__(self) -> str:
        return (
            f"RegulationVersion(id={self.id!r}, regulation_id={self.regulation_id!r}, "
            f"version_label={self.version_label!r}, is_current={self.is_current!r})"
        )
