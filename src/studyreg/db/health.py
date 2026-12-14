"""Read-only database connectivity, extension, and vector-schema health checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from studyreg.config import Settings, get_settings
from studyreg.db.session import get_engine
from studyreg.models.validators import sanitize_error_message

VECTOR_TYPE_PATTERN = re.compile(r"^vector\((\d+)\)$", re.IGNORECASE)


class DatabaseHealthStatus(StrEnum):
    """Structured database readiness classification."""

    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    MISMATCH = "mismatch"


@dataclass(frozen=True, slots=True)
class DatabaseHealthReport:
    """Credential-free result of a read-only PostgreSQL + pgvector health check."""

    status: DatabaseHealthStatus
    database: str | None = None
    schema: str | None = None
    vector_extension_version: str | None = None
    embedding_dimension: int | None = None
    error_code: str | None = None
    diagnostic: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        """Return a sanitized payload safe for API health responses."""
        return {
            "status": self.status.value,
            "database": self.database,
            "schema": self.schema,
            "vector_extension_version": self.vector_extension_version,
            "embedding_dimension": self.embedding_dimension,
            "error_code": self.error_code,
        }


def check_database_health(
    engine: Engine | None = None,
    settings: Settings | None = None,
) -> DatabaseHealthReport:
    """Verify PostgreSQL connectivity, active database/schema, pgvector, and vector(D).

    Executes read-only queries only and never exposes credentials or raw exceptions.
    """
    cfg = settings or get_settings()
    target_engine = engine if engine is not None else get_engine()

    try:
        with target_engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar_one()

            active_db, active_schema = conn.execute(
                text("SELECT current_database(), current_schema()")
            ).one()

            if active_db != cfg.DATABASE_DB:
                conn.rollback()
                return DatabaseHealthReport(
                    status=DatabaseHealthStatus.MISMATCH,
                    database=active_db,
                    schema=active_schema,
                    error_code="DATABASE_MISMATCH",
                    diagnostic=f"Expected database '{cfg.DATABASE_DB}', got '{active_db}'.",
                )

            if active_schema != cfg.DATABASE_SCHEMA:
                conn.rollback()
                return DatabaseHealthReport(
                    status=DatabaseHealthStatus.MISMATCH,
                    database=active_db,
                    schema=active_schema,
                    error_code="SCHEMA_MISMATCH",
                    diagnostic=f"Expected schema '{cfg.DATABASE_SCHEMA}', got '{active_schema}'.",
                )

            vector_ver = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one_or_none()
            if not vector_ver:
                conn.rollback()
                return DatabaseHealthReport(
                    status=DatabaseHealthStatus.MISMATCH,
                    database=active_db,
                    schema=active_schema,
                    error_code="VECTOR_EXTENSION_MISSING",
                    diagnostic="PostgreSQL 'vector' extension is not installed in database.",
                )

            col_type = conn.execute(
                text(
                    "SELECT format_type(a.atttypid, a.atttypmod) "
                    "FROM pg_attribute a "
                    "JOIN pg_class c ON c.oid = a.attrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema "
                    "AND c.relname = 'chunk_embeddings' "
                    "AND a.attname = 'embedding' "
                    "AND NOT a.attisdropped"
                ),
                {"schema": cfg.DATABASE_SCHEMA},
            ).scalar_one_or_none()

            conn.rollback()

            actual_dim: int | None = None
            if isinstance(col_type, str):
                match = VECTOR_TYPE_PATTERN.match(col_type.strip())
                if match:
                    actual_dim = int(match.group(1))

            if actual_dim != cfg.EMBEDDING_DIMENSIONS:
                return DatabaseHealthReport(
                    status=DatabaseHealthStatus.MISMATCH,
                    database=active_db,
                    schema=active_schema,
                    vector_extension_version=str(vector_ver),
                    embedding_dimension=actual_dim,
                    error_code="EMBEDDING_DIMENSION_MISMATCH",
                    diagnostic=(
                        f"Expected chunk_embeddings.embedding vector({cfg.EMBEDDING_DIMENSIONS}), "
                        f"got {col_type!r}."
                    ),
                )

            return DatabaseHealthReport(
                status=DatabaseHealthStatus.HEALTHY,
                database=active_db,
                schema=active_schema,
                vector_extension_version=str(vector_ver),
                embedding_dimension=actual_dim,
            )
    except SQLAlchemyError as exc:
        orig_diag = getattr(getattr(exc, "orig", None), "diag", None)
        primary_msg = getattr(orig_diag, "message_primary", None)
        sanitized = sanitize_error_message(primary_msg) if primary_msg else None
        detail = f"{type(exc).__name__}: {sanitized}" if sanitized else type(exc).__name__
        return DatabaseHealthReport(
            status=DatabaseHealthStatus.UNHEALTHY,
            error_code="DB_CONNECTION_ERROR",
            diagnostic=detail,
        )
