"""Isolated live PostgreSQL tests for Alembic revision 864b337b90e9 downgrade guard."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic import command, op
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.util import CommandError
from sqlalchemy import Connection, text
from sqlalchemy.exc import ProgrammingError

from studyreg.config import get_settings
from studyreg.db.base import Base

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_ENV_PATH = PROJECT_ROOT / "alembic" / "env.py"
MIGRATION_PATH = (
    PROJECT_ROOT / "alembic" / "versions" / "864b337b90e9_enforce_schema_lifecycle_invariants.py"
)


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def _isolated_migration_ops() -> Iterator[tuple[Connection, ModuleType]]:
    """Bind revision 864b337b90e9 to an uncommitted PostgreSQL DDL transaction."""
    alembic_env = _load_module("alembic_env_isolated", ALEMBIC_ENV_PATH)
    mig = _load_module("mig_864b337b90e9_isolated", MIGRATION_PATH)
    engine = alembic_env.build_migration_engine(get_settings())
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                migration_ctx = MigrationContext.configure(
                    connection=conn,
                    opts={
                        "target_metadata": Base.metadata,
                        "version_table_schema": "studyreg",
                        "include_schemas": True,
                    },
                )
                with migration_ctx.begin_transaction():
                    with Operations.context(migration_ctx):
                        # Patch op._proxy if needed by pointing module context via Operations.
                        assert op.get_bind() is conn
                        yield conn, mig
            finally:
                tx.rollback()
    finally:
        engine.dispose()


def _schema_snapshot(conn: Connection) -> dict[str, Any]:
    is_nullable = conn.execute(
        text(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'studyreg' "
            "AND table_name = 'upload_intents' "
            "AND column_name = 'lease_expires_at'"
        )
    ).scalar_one()
    constraints = {
        row[0]
        for row in conn.execute(
            text(
                "SELECT conname FROM pg_constraint c "
                "JOIN pg_namespace n ON n.oid = c.connamespace "
                "WHERE n.nspname = 'studyreg'"
            )
        ).fetchall()
    }
    indexes = {
        row[0]
        for row in conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'studyreg'")
        ).fetchall()
    }
    return {
        "lease_is_nullable": is_nullable,
        "constraints": constraints,
        "indexes": indexes,
    }


def _seed_reg_version(conn: Connection) -> tuple[uuid.UUID, uuid.UUID]:
    inst_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    conn.execute(
        text("INSERT INTO studyreg.institutions (id, name) VALUES (:id, :name)"),
        {"id": inst_id, "name": f"Test Uni {inst_id.hex[:8]}"},
    )
    conn.execute(
        text(
            "INSERT INTO studyreg.regulations (id, institution_id, title) "
            "VALUES (:id, :inst_id, 'Isolated Test Reg')"
        ),
        {"id": reg_id, "inst_id": inst_id},
    )
    conn.execute(
        text(
            "INSERT INTO studyreg.regulation_versions "
            "(id, regulation_id, version_label, valid_from, is_current) "
            "VALUES (:id, :reg_id, '2026', :valid_from, false)"
        ),
        {"id": ver_id, "reg_id": reg_id, "valid_from": date(2026, 1, 1)},
    )
    return reg_id, ver_id


def test_downgrade_succeeds_when_upload_intents_empty_and_reupgrades() -> None:
    """Isolated downgrade and re-upgrade succeed cleanly when upload_intents has no rows."""
    with _isolated_migration_ops() as (conn, mig):
        existing_rows = conn.execute(text("SELECT COUNT(*) FROM studyreg.upload_intents")).scalar()
        assert existing_rows == 0

        mig.downgrade()
        downgraded = _schema_snapshot(conn)
        assert downgraded["lease_is_nullable"] == "NO"
        assert "ck_upload_intents_status_lease_state" not in downgraded["constraints"]
        assert "ck_upload_intents_worker_lease_pairing" not in downgraded["constraints"]
        assert "fk_query_logs_version_same_regulation" not in downgraded["constraints"]
        assert "ix_chunk_embeddings_embedding_hnsw_cosine" in downgraded["indexes"]

        mig.upgrade()
        reupgraded = _schema_snapshot(conn)
        assert reupgraded["lease_is_nullable"] == "YES"
        assert "ck_upload_intents_status_lease_state" in reupgraded["constraints"]
        assert "ck_upload_intents_worker_lease_pairing" in reupgraded["constraints"]
        assert "fk_query_logs_version_same_regulation" in reupgraded["constraints"]
        assert "ix_chunk_embeddings_embedding_hnsw_cosine" not in reupgraded["indexes"]


def test_downgrade_succeeds_when_all_upload_intents_have_non_null_leases() -> None:
    """Isolated downgrade succeeds when existing upload_intents all have non-null leases."""
    with _isolated_migration_ops() as (conn, mig):
        _, ver_id = _seed_reg_version(conn)
        intent_id = uuid.uuid4()
        doc_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO studyreg.upload_intents "
                "(id, regulation_version_id, source_document_id, target_storage_key, "
                "expected_sha256, status, worker_id, lease_expires_at) "
                "VALUES (:id, :vid, :did, :skey, :sha, 'promoting', 'worker-1', now())"
            ),
            {
                "id": intent_id,
                "vid": ver_id,
                "did": doc_id,
                "skey": f"documents/{ver_id}/{doc_id}.pdf",
                "sha": "a" * 64,
            },
        )

        mig.downgrade()
        downgraded = _schema_snapshot(conn)
        assert downgraded["lease_is_nullable"] == "NO"

        # Verify the leased row remained intact and upgrade restores cleanly.
        row_count = conn.execute(
            text("SELECT COUNT(*) FROM studyreg.upload_intents WHERE id = :id"),
            {"id": intent_id},
        ).scalar_one()
        assert row_count == 1
        mig.upgrade()


def test_downgrade_blocked_before_schema_changes_when_terminal_intent_has_null_lease() -> None:
    """Guard blocks downgrade cleanly without altering schema or terminal upload_intents rows."""
    with _isolated_migration_ops() as (conn, mig):
        _, ver_id = _seed_reg_version(conn)
        intent_id = uuid.uuid4()
        doc_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO studyreg.upload_intents "
                "(id, regulation_version_id, source_document_id, target_storage_key, "
                "expected_sha256, status, worker_id, lease_expires_at) "
                "VALUES (:id, :vid, :did, :skey, :sha, 'registered', NULL, NULL)"
            ),
            {
                "id": intent_id,
                "vid": ver_id,
                "did": doc_id,
                "skey": f"documents/{ver_id}/{doc_id}.pdf",
                "sha": "b" * 64,
            },
        )
        before = _schema_snapshot(conn)

        with pytest.raises(CommandError, match="lease_expires_at IS NULL"):
            mig.downgrade()

        after = _schema_snapshot(conn)
        assert after == before

        # Terminal row remains completely unmodified.
        row = conn.execute(
            text(
                "SELECT status, worker_id, lease_expires_at "
                "FROM studyreg.upload_intents WHERE id = :id"
            ),
            {"id": intent_id},
        ).fetchone()
        assert row == ("registered", None, None)


def test_offline_downgrade_do_guard_enforced_by_postgres() -> None:
    """Generated offline DO block passes when clean and raises on live PG15 if NULL leases exist."""
    buf = io.StringIO()
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    with contextlib.redirect_stdout(buf):
        command.downgrade(cfg, "864b337b90e9:84a9e3cf0a71", sql=True)
    sql = buf.getvalue()

    marker_start = "DO $studyreg_downgrade_guard$"
    marker_end = "$studyreg_downgrade_guard$;"
    start = sql.index(marker_start)
    end = sql.index(marker_end) + len(marker_end)
    guard_sql = sql[start:end]

    with _isolated_migration_ops() as (conn, _mig):
        # Empty table: DO block passes cleanly without exception.
        conn.execute(text(guard_sql))

        # Terminal row with lease_expires_at IS NULL: DO block raises in PostgreSQL 15.
        _, ver_id = _seed_reg_version(conn)
        doc_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO studyreg.upload_intents "
                "(id, regulation_version_id, source_document_id, target_storage_key, "
                "expected_sha256, status, worker_id, lease_expires_at) "
                "VALUES (:id, :vid, :did, :skey, :sha, 'cleaned', NULL, NULL)"
            ),
            {
                "id": uuid.uuid4(),
                "vid": ver_id,
                "did": doc_id,
                "skey": f"documents/{ver_id}/{doc_id}.pdf",
                "sha": "c" * 64,
            },
        )
        sp = conn.begin_nested()
        try:
            with pytest.raises(ProgrammingError, match="lease_expires_at IS NULL"):
                conn.execute(text(guard_sql))
        finally:
            sp.rollback()
