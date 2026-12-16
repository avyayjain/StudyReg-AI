"""ORM model for PII-scrubbed student query telemetry and retrieval diagnostics."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Uuid,
    event,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from studyreg.models.enums import QueryLanguage, RetrievalMode
from studyreg.models.validators import (
    sanitize_retrieval_metadata,
    sanitize_scrubbed_text,
    validate_non_negative_int,
)

if TYPE_CHECKING:
    from studyreg.models.feedback import Feedback
    from studyreg.models.regulation import Regulation
    from studyreg.models.regulation_version import RegulationVersion
    from studyreg.models.study_program import StudyProgram

MAX_QUERY_LOG_TEXT_LENGTH = 2000


class QueryLog(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Stores PII-scrubbed query telemetry without raw prompts or full regulation dumps."""

    __tablename__ = "query_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["regulation_version_id", "regulation_id"],
            ["studyreg.regulation_versions.id", "studyreg.regulation_versions.regulation_id"],
            ondelete="RESTRICT",
            name="fk_query_logs_version_same_regulation",
        ),
        CheckConstraint(
            "regulation_version_id IS NULL OR regulation_id IS NOT NULL",
            name="version_requires_regulation",
        ),
        CheckConstraint(
            f"char_length(btrim(scrubbed_query_text)) BETWEEN 1 AND {MAX_QUERY_LOG_TEXT_LENGTH}",
            name="scrubbed_query_text_non_empty",
        ),
        CheckConstraint(
            "detected_language IN ('de', 'en', 'unknown')",
            name="detected_language_valid",
        ),
        CheckConstraint(
            "answer_language IN ('de', 'en', 'unknown')",
            name="answer_language_valid",
        ),
        CheckConstraint(
            "retrieval_mode IN ('hybrid', 'semantic', 'lexical', 'none')",
            name="retrieval_mode_valid",
        ),
        CheckConstraint("retrieved_chunk_count >= 0", name="retrieved_chunk_count_non_negative"),
        CheckConstraint("cited_chunk_count >= 0", name="cited_chunk_count_non_negative"),
        CheckConstraint(
            "retrieval_latency_ms IS NULL OR retrieval_latency_ms >= 0",
            name="retrieval_latency_non_negative",
        ),
        CheckConstraint(
            "generation_latency_ms IS NULL OR generation_latency_ms >= 0",
            name="generation_latency_non_negative",
        ),
        CheckConstraint("total_latency_ms >= 0", name="total_latency_non_negative"),
        CheckConstraint(
            "NOT abstained OR (abstention_reason IS NOT NULL "
            "AND char_length(btrim(abstention_reason)) > 0)",
            name="abstained_requires_reason",
        ),
        Index("ix_query_logs_created_at", "created_at"),
        Index(
            "ix_query_logs_regulation_version_created",
            "regulation_version_id",
            "created_at",
        ),
        Index("ix_query_logs_abstained_created", "abstained", "created_at"),
        Index("ix_query_logs_study_program_created", "study_program_id", "created_at"),
    )

    study_program_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.study_programs.id", ondelete="RESTRICT"),
        nullable=True,
    )
    regulation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    regulation_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.regulation_versions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    scrubbed_query_text: Mapped[str] = mapped_column(
        String(MAX_QUERY_LOG_TEXT_LENGTH),
        nullable=False,
    )
    detected_language: Mapped[str] = mapped_column(String(16), nullable=False)
    answer_language: Mapped[str] = mapped_column(String(16), nullable=False)
    retrieval_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RetrievalMode.HYBRID.value,
        server_default=text("'hybrid'"),
    )
    retrieved_chunk_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    cited_chunk_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    retrieval_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    abstained: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    abstention_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    llm_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    retrieval_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    generation_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)

    study_program: Mapped[StudyProgram | None] = relationship(
        "StudyProgram",
        foreign_keys="[QueryLog.study_program_id]",
    )
    regulation: Mapped[Regulation | None] = relationship(
        "Regulation",
        foreign_keys="[QueryLog.regulation_id]",
    )
    regulation_version: Mapped[RegulationVersion | None] = relationship(
        "RegulationVersion",
        foreign_keys="[QueryLog.regulation_version_id, QueryLog.regulation_id]",
        overlaps="regulation",
    )
    feedback_entries: Mapped[list[Feedback]] = relationship(
        "Feedback",
        back_populates="query_log",
        passive_deletes=True,
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("retrieval_mode", RetrievalMode.HYBRID.value)
        kwargs.setdefault("retrieved_chunk_count", 0)
        kwargs.setdefault("cited_chunk_count", 0)
        kwargs.setdefault("abstained", False)
        super().__init__(**kwargs)
        self.validate_abstention_state()
        self.validate_regulation_consistency()

    def validate_abstention_state(self) -> None:
        """Require a non-empty abstention reason whenever abstained=True."""
        if self.abstained and (not self.abstention_reason or not self.abstention_reason.strip()):
            raise ValueError("abstention_reason is required when abstained is True.")

    def validate_regulation_consistency(self) -> None:
        """Enforce nullable pairing and matching regulation between regulation & version."""
        if self.regulation_version is not None and self.regulation_id is None:
            self.regulation_id = self.regulation_version.regulation_id
        if self.regulation_version_id is not None and self.regulation_id is None:
            raise ValueError("regulation_id is required when regulation_version_id is provided.")
        if (
            self.regulation_version is not None
            and self.regulation_id is not None
            and self.regulation_version.regulation_id is not None
            and self.regulation_version.regulation_id != self.regulation_id
        ):
            raise ValueError("regulation_version must belong to the same regulation.")
        if (
            self.regulation is not None
            and self.regulation_version is not None
            and self.regulation.id is not None
            and self.regulation_version.regulation_id is not None
            and self.regulation_version.regulation_id != self.regulation.id
        ):
            raise ValueError("regulation_version must belong to the same regulation.")

    @validates("scrubbed_query_text")
    def _validate_scrubbed_query_text(self, _key: str, value: str) -> str:
        result = sanitize_scrubbed_text(
            value,
            field_name="scrubbed_query_text",
            max_length=MAX_QUERY_LOG_TEXT_LENGTH,
            required=True,
        )
        assert result is not None
        return result

    @validates("detected_language")
    def _validate_detected_language(self, _key: str, value: str | QueryLanguage) -> str:
        return QueryLanguage(value).value

    @validates("answer_language")
    def _validate_answer_language(self, _key: str, value: str | QueryLanguage) -> str:
        return QueryLanguage(value).value

    @validates("retrieval_mode")
    def _validate_retrieval_mode(self, _key: str, value: str | RetrievalMode) -> str:
        return RetrievalMode(value).value

    @validates("retrieved_chunk_count")
    def _validate_retrieved_chunk_count(self, _key: str, value: int) -> int:
        res = validate_non_negative_int(value, field_name="retrieved_chunk_count", required=True)
        assert res is not None
        return res

    @validates("cited_chunk_count")
    def _validate_cited_chunk_count(self, _key: str, value: int) -> int:
        res = validate_non_negative_int(value, field_name="cited_chunk_count", required=True)
        assert res is not None
        return res

    @validates("retrieval_latency_ms")
    def _validate_retrieval_latency_ms(self, _key: str, value: int | None) -> int | None:
        return validate_non_negative_int(value, field_name="retrieval_latency_ms", required=False)

    @validates("generation_latency_ms")
    def _validate_generation_latency_ms(self, _key: str, value: int | None) -> int | None:
        return validate_non_negative_int(value, field_name="generation_latency_ms", required=False)

    @validates("total_latency_ms")
    def _validate_total_latency_ms(self, _key: str, value: int) -> int:
        res = validate_non_negative_int(value, field_name="total_latency_ms", required=True)
        assert res is not None
        return res

    @validates("retrieval_metadata")
    def _validate_retrieval_metadata(
        self,
        _key: str,
        value: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        return sanitize_retrieval_metadata(value)

    @validates("abstention_reason")
    def _validate_abstention_reason(self, _key: str, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("abstention_reason must be non-empty when provided.")
        return value.strip()[:128]

    @validates("regulation")
    def _validate_regulation(self, _key: str, value: Regulation | None) -> Regulation | None:
        if (
            value is not None
            and self.regulation_version is not None
            and self.regulation_version.regulation_id is not None
            and value.id is not None
            and self.regulation_version.regulation_id != value.id
        ):
            raise ValueError("regulation_version must belong to the same regulation.")
        return value

    @validates("regulation_version")
    def _validate_regulation_version(
        self,
        _key: str,
        value: RegulationVersion | None,
    ) -> RegulationVersion | None:
        if value is not None:
            if (
                self.regulation_id is not None
                and value.regulation_id is not None
                and value.regulation_id != self.regulation_id
            ):
                raise ValueError("regulation_version must belong to the same regulation.")
            if self.regulation_id is None and value.regulation_id is not None:
                self.regulation_id = value.regulation_id
        return value

    def __repr__(self) -> str:
        return (
            f"QueryLog(id={self.id!r}, regulation_version_id={self.regulation_version_id!r}, "
            f"abstained={self.abstained!r}, total_latency_ms={self.total_latency_ms!r})"
        )


@event.listens_for(QueryLog, "before_insert")
@event.listens_for(QueryLog, "before_update")
def _validate_query_log_before_persist(_mapper: Any, _connection: Any, target: QueryLog) -> None:
    target.validate_abstention_state()
    target.validate_regulation_consistency()
