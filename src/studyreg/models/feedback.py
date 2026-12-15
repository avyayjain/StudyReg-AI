"""ORM model for anonymous quality feedback linked to QueryLog."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import FeedbackCategory, FeedbackRating
from studyreg.models.validators import sanitize_scrubbed_text

if TYPE_CHECKING:
    from studyreg.models.query_log import QueryLog

MAX_FEEDBACK_COMMENT_LENGTH = 1000


class Feedback(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Stores structured user feedback with PII-scrubbed optional comment."""

    __tablename__ = "feedback"
    __table_args__ = (
        CheckConstraint(
            "rating IN ('helpful', 'unhelpful')",
            name="rating_valid",
        ),
        CheckConstraint(
            "category IN ('accurate', 'wrong_citation', 'hallucination', "
            "'missing_info', 'ocr_or_table_error', 'other')",
            name="category_valid",
        ),
        CheckConstraint(
            "scrubbed_comment IS NULL OR "
            f"(char_length(btrim(scrubbed_comment)) >= 1 "
            f"AND char_length(scrubbed_comment) <= {MAX_FEEDBACK_COMMENT_LENGTH})",
            name="scrubbed_comment_bounded",
        ),
        Index("ix_feedback_query_id", "query_id"),
        Index("ix_feedback_rating_category", "rating", "category"),
        Index("ix_feedback_created_at", "created_at"),
    )

    query_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.query_logs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    rating: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    scrubbed_comment: Mapped[str | None] = mapped_column(
        String(MAX_FEEDBACK_COMMENT_LENGTH),
        nullable=True,
    )

    query_log: Mapped[QueryLog] = relationship("QueryLog", back_populates="feedback_entries")

    @validates("rating")
    def _validate_rating(self, _key: str, value: str | FeedbackRating) -> str:
        return FeedbackRating(value).value

    @validates("category")
    def _validate_category(self, _key: str, value: str | FeedbackCategory) -> str:
        return FeedbackCategory(value).value

    @validates("scrubbed_comment")
    def _validate_scrubbed_comment(self, _key: str, value: str | None) -> str | None:
        return sanitize_scrubbed_text(
            value,
            field_name="scrubbed_comment",
            max_length=MAX_FEEDBACK_COMMENT_LENGTH,
            required=False,
        )

    def __repr__(self) -> str:
        return (
            f"Feedback(id={self.id!r}, query_id={self.query_id!r}, "
            f"rating={self.rating!r}, category={self.category!r})"
        )
