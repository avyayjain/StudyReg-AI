"""Integration tests for PostgreSQL 15 + pgvector runtime database access layer."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from studyreg.config import get_settings
from studyreg.db import (
    DatabaseHealthStatus,
    check_database_health,
    create_db_engine,
    create_session_factory,
    db_session,
)
from studyreg.models import Institution, Regulation

pytestmark = pytest.mark.integration


def test_live_database_health_check_with_runtime_role() -> None:
    """Runtime engine connects as studyreg_app and reports HEALTHY with vector(384)."""
    settings = get_settings()
    engine = create_db_engine(settings)
    try:
        report = check_database_health(engine=engine, settings=settings)
        assert report.status is DatabaseHealthStatus.HEALTHY
        assert report.database == "studyreg_ai"
        assert report.schema == "studyreg"
        assert report.vector_extension_version == "1.0.0"
        assert report.embedding_dimension == 384
        assert report.error_code is None
    finally:
        engine.dispose()


def test_live_session_rollback_on_exception_leaves_zero_persisted_rows() -> None:
    """db_session rolls back failed transactions cleanly under runtime studyreg_app role."""
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    marker_id = uuid.uuid4()

    try:
        with pytest.raises(RuntimeError, match="forced_rollback"):
            with db_session(factory) as session:
                inst = Institution(
                    id=uuid.uuid4(),
                    name=f"Test University {marker_id.hex[:8]}",
                )
                reg = Regulation(
                    id=marker_id,
                    institution_id=inst.id,
                    title="Transient Integration Test Regulation",
                )
                session.add_all([inst, reg])
                session.flush()
                raise RuntimeError("forced_rollback")

        with db_session(factory) as verify_session:
            count = verify_session.execute(
                text("SELECT count(*) FROM studyreg.regulations WHERE id = :id"),
                {"id": marker_id},
            ).scalar_one()
            assert count == 0
    finally:
        engine.dispose()
