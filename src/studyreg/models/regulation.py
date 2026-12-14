"""ORM model for top-level university study and examination regulations."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from studyreg.models.regulation_version import RegulationVersion


class Regulation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical identity of a university regulation across all historical versions."""

    __tablename__ = "regulations"
    __table_args__ = (
        Index("ix_regulations_institution", "institution"),
        Index("ix_regulations_regulation_code", "regulation_code"),
        Index("ix_regulations_title", "title"),
    )

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    institution: Mapped[str] = mapped_column(String(255), nullable=False)
    regulation_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    versions: Mapped[list[RegulationVersion]] = relationship(
        "RegulationVersion",
        back_populates="regulation",
        passive_deletes=True,
    )

    @validates("title", "institution")
    def _validate_required_text(self, key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string.")
        return value.strip()

    def __repr__(self) -> str:
        return (
            f"Regulation(id={self.id!r}, title={self.title!r}, "
            f"institution={self.institution!r}, code={self.regulation_code!r})"
        )
