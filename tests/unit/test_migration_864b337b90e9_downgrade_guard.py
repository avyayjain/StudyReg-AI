"""Unit tests for downgrade guard in Alembic revision 864b337b90e9."""

from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.util import CommandError

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    PROJECT_ROOT / "alembic" / "versions" / "864b337b90e9_enforce_schema_lifecycle_invariants.py"
)


def _load_migration_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mig_864b337b90e9", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_downgrade_blocked_before_any_schema_change_when_null_lease_rows_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard raises CommandError before executing any DDL if lease_expires_at IS NULL rows exist."""
    mig = _load_migration_module()
    executed_sql: list[str] = []
    ddl_calls: list[str] = []

    class _FakeResult:
        def scalar_one(self) -> int:
            return 2

    class _FakeBind:
        def execute(self, stmt: Any) -> _FakeResult:
            executed_sql.append(str(stmt))
            return _FakeResult()

    monkeypatch.setattr(mig.op, "get_context", lambda: SimpleNamespace(as_sql=False))
    monkeypatch.setattr(mig.op, "get_bind", lambda: _FakeBind())
    monkeypatch.setattr(mig.op, "f", lambda name: name)
    monkeypatch.setattr(
        mig.op, "drop_constraint", lambda *a, **kw: ddl_calls.append("drop_constraint")
    )
    monkeypatch.setattr(mig.op, "alter_column", lambda *a, **kw: ddl_calls.append("alter_column"))
    monkeypatch.setattr(mig.op, "create_index", lambda *a, **kw: ddl_calls.append("create_index"))

    with pytest.raises(CommandError, match="lease_expires_at IS NULL"):
        mig.downgrade()

    assert len(executed_sql) == 1
    assert "studyreg.upload_intents" in executed_sql[0]
    assert "DELETE" not in executed_sql[0].upper()
    assert "UPDATE" not in executed_sql[0].upper()
    assert ddl_calls == []


def test_downgrade_proceeds_when_no_null_lease_rows_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When zero rows have lease_expires_at IS NULL, downgrade executes expected DDL."""
    mig = _load_migration_module()
    ddl_calls: list[str] = []

    class _FakeResult:
        def scalar_one(self) -> int:
            return 0

    class _FakeBind:
        def execute(self, _stmt: Any) -> _FakeResult:
            return _FakeResult()

    monkeypatch.setattr(mig.op, "get_context", lambda: SimpleNamespace(as_sql=False))
    monkeypatch.setattr(mig.op, "get_bind", lambda: _FakeBind())
    monkeypatch.setattr(mig.op, "f", lambda name: name)
    monkeypatch.setattr(
        mig.op, "drop_constraint", lambda name, *a, **kw: ddl_calls.append(f"drop:{name}")
    )
    monkeypatch.setattr(
        mig.op, "alter_column", lambda tbl, col, *a, **kw: ddl_calls.append(f"alter:{tbl}.{col}")
    )
    monkeypatch.setattr(
        mig.op, "create_index", lambda name, *a, **kw: ddl_calls.append(f"index:{name}")
    )

    mig.downgrade()

    assert "alter:upload_intents.lease_expires_at" in ddl_calls
    assert "drop:ck_upload_intents_status_lease_state" in ddl_calls
    assert "drop:ck_upload_intents_worker_lease_pairing" in ddl_calls
    assert "drop:fk_query_logs_version_same_regulation" in ddl_calls
    assert "drop:uq_regulation_versions_id_regulation_id" in ddl_calls
    assert "index:ix_chunk_embeddings_embedding_hnsw_cosine" in ddl_calls


def test_downgrade_offline_mode_emits_guard_do_block_before_ddl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline SQL generation emits the DO guard block before any schema DDL."""
    mig = _load_migration_module()
    ops_log: list[str] = []

    monkeypatch.setattr(mig.op, "get_context", lambda: SimpleNamespace(as_sql=True))
    monkeypatch.setattr(
        mig.op, "get_bind", lambda: pytest.fail("get_bind should not be called in offline mode")
    )
    monkeypatch.setattr(mig.op, "f", lambda name: name)
    monkeypatch.setattr(mig.op, "execute", lambda sql, **kw: ops_log.append(f"execute:{sql}"))
    monkeypatch.setattr(
        mig.op, "drop_constraint", lambda name, *a, **kw: ops_log.append(f"drop:{name}")
    )
    monkeypatch.setattr(
        mig.op, "alter_column", lambda tbl, col, *a, **kw: ops_log.append(f"alter:{tbl}.{col}")
    )
    monkeypatch.setattr(
        mig.op, "create_index", lambda name, *a, **kw: ops_log.append(f"index:{name}")
    )

    mig.downgrade()
    assert len(ops_log) == 8
    assert ops_log[0].startswith("execute:DO $studyreg_downgrade_guard$")
    assert "FROM studyreg.upload_intents" in ops_log[0]
    assert "WHERE lease_expires_at IS NULL" in ops_log[0]
    assert "RAISE EXCEPTION" in ops_log[0]
    assert all(not entry.startswith("execute:") for entry in ops_log[1:])


def test_alembic_offline_downgrade_sql_contains_guard_before_all_ddl() -> None:
    """Alembic --sql output emits the PostgreSQL DO guard strictly before every DDL statement."""
    buf = io.StringIO()
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    with contextlib.redirect_stdout(buf):
        command.downgrade(cfg, "864b337b90e9:84a9e3cf0a71", sql=True)
    sql = buf.getvalue()

    guard_start = sql.find("DO $studyreg_downgrade_guard$")
    guard_end = sql.find("$studyreg_downgrade_guard$;")
    assert guard_start != -1
    assert guard_end > guard_start
    assert "$studyreg_downgrade_guard$;;" not in sql

    guard_body = sql[guard_start:guard_end]
    assert "studyreg.upload_intents" in guard_body
    assert "lease_expires_at IS NULL" in guard_body
    assert "RAISE EXCEPTION" in guard_body

    for ddl_marker in ("DROP CONSTRAINT", "ALTER COLUMN", "ALTER TABLE", "CREATE INDEX"):
        ddl_pos = sql.find(ddl_marker)
        assert ddl_pos != -1, f"Expected {ddl_marker!r} in downgrade SQL"
        assert guard_end < ddl_pos, f"Guard must appear before {ddl_marker!r}"
