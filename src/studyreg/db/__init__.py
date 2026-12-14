"""Database connectivity, session management, health checks, and ORM base."""

from __future__ import annotations

from studyreg.db.base import (
    DEFAULT_APPLICATION_SCHEMA,
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from studyreg.db.health import (
    DatabaseHealthReport,
    DatabaseHealthStatus,
    check_database_health,
)
from studyreg.db.session import (
    create_db_engine,
    create_session_factory,
    db_session,
    dispose_engine,
    get_db_session,
    get_engine,
    get_session_factory,
)

__all__ = [
    "Base",
    "CreatedAtMixin",
    "DEFAULT_APPLICATION_SCHEMA",
    "DatabaseHealthReport",
    "DatabaseHealthStatus",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "check_database_health",
    "create_db_engine",
    "create_session_factory",
    "db_session",
    "dispose_engine",
    "get_db_session",
    "get_engine",
    "get_session_factory",
]
