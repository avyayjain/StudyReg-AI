"""ORM model for dense pgvector embeddings bound to retrieval chunks and model IDs.

Vector dimension strategy:
- This table fixes its pgvector column at `DEFAULT_EMBEDDING_DIMENSIONS` (384 for
  `intfloat/multilingual-e5-small`) and enforces `dimensions = 384` at both Python
  and database levels so incompatible embedding spaces are never silently mixed.
- Future models with different dimensions (e.g. 768 or 1024) should use dedicated
  dimension-specific tables or partial expression-indexed storage rather than mixing
  dimensions inside a single typed `Vector(384)` column.
- Candidate HNSW index (deferred until the Phase 1 Golden Evaluation Set
  retrieval benchmark gate completes; do not create in production metadata
  from EXPLAIN/syntax checks alone):
  `Index("ix_chunk_embeddings_embedding_hnsw_cosine", "embedding",
  postgresql_using="hnsw", postgresql_with={"m": 16, "ef_construction": 64},
  postgresql_ops={"embedding": "vector_cosine_ops"})`
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from studyreg.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from studyreg.models.chunk import Chunk

DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
DEFAULT_EMBEDDING_DIMENSIONS = 384
HNSW_BENCHMARK_CANDIDATE: dict[str, object] = {
    "index_name": "ix_chunk_embeddings_embedding_hnsw_cosine",
    "method": "hnsw",
    "opclass": "vector_cosine_ops",
    "with": {"m": 16, "ef_construction": 64},
}


class ChunkEmbedding(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Stores a single model's dense vector embedding for a Chunk."""

    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id",
            "model_name",
            name="uq_chunk_embeddings_chunk_model",
        ),
        CheckConstraint("dimensions > 0", name="dimensions_positive"),
        CheckConstraint(
            f"dimensions = {DEFAULT_EMBEDDING_DIMENSIONS}",
            name="dimensions_match_column",
        ),
        Index("ix_chunk_embeddings_chunk_id", "chunk_id"),
        Index("ix_chunk_embeddings_model_name", "model_name"),
    )

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("studyreg.chunks.id", ondelete="RESTRICT"),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default=DEFAULT_EMBEDDING_MODEL,
    )
    dimensions: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_EMBEDDING_DIMENSIONS,
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(DEFAULT_EMBEDDING_DIMENSIONS),
        nullable=False,
    )

    chunk: Mapped[Chunk] = relationship("Chunk", back_populates="embeddings")

    @validates("model_name")
    def _validate_model_name(self, _key: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("model_name must be a non-empty string.")
        return value.strip()

    @validates("dimensions")
    def _validate_dimensions(self, _key: str, value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("dimensions must be a positive integer.")
        if value != DEFAULT_EMBEDDING_DIMENSIONS:
            raise ValueError(
                f"ChunkEmbedding column requires dimensions={DEFAULT_EMBEDDING_DIMENSIONS}, "
                f"got {value}."
            )
        return value

    @validates("embedding")
    def _validate_embedding(self, _key: str, value: Sequence[float]) -> list[float]:
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ValueError("embedding must be a sequence of numeric floats.")
        if len(value) != DEFAULT_EMBEDDING_DIMENSIONS:
            raise ValueError(
                f"embedding length must equal {DEFAULT_EMBEDDING_DIMENSIONS}, got {len(value)}."
            )
        normalized: list[float] = []
        for elem in value:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise ValueError("embedding elements must be numeric.")
            as_float = float(elem)
            if not math.isfinite(as_float):
                raise ValueError("embedding elements must be finite numbers.")
            normalized.append(as_float)
        return normalized

    def __repr__(self) -> str:
        return (
            f"ChunkEmbedding(id={self.id!r}, chunk_id={self.chunk_id!r}, "
            f"model_name={self.model_name!r}, dimensions={self.dimensions!r})"
        )
