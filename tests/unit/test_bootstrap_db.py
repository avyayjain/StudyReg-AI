"""Unit tests for PostgreSQL bootstrap script safety guardrails."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from studyreg.config import Settings

pytestmark = pytest.mark.unit

BOOTSTRAP_PATH = Path(__file__).resolve().parents[2] / "scripts" / "bootstrap_db.py"
_SPEC = importlib.util.spec_from_file_location("bootstrap_db", BOOTSTRAP_PATH)
assert _SPEC is not None and _SPEC.loader is not None
bootstrap_db = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bootstrap_db)

TEST_APP_PASS = "StrongAppPass#99"
TEST_MIG_PASS = "StrongMigPass#88"
TEST_ADMIN_PASS = "StrongAdminPass#77"


def _make_settings(
    app_pass: str = TEST_APP_PASS,
    mig_pass: str = TEST_MIG_PASS,
) -> Settings:
    return Settings(
        _env_file=None,
        APP_ENV="development",
        DEBUG=True,
        SECRET_KEY="test-secret-key-value",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS=app_pass,
        DATABASE_HOST="localhost",
        DATABASE_PORT=5432,
        DATABASE_DB="studyreg_ai",
        DATABASE_SCHEMA="studyreg",
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS=mig_pass,
    )


class _FakeCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self._next_one: Any = None
        self._next_all: list[tuple[Any, ...]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        rendered = query.as_string(None) if isinstance(query, sql.Composable) else str(query)
        self.state["executed"].append((rendered, params))

        fail_on = self.state.get("fail_on_substring")
        if fail_on and fail_on in rendered:
            raise psycopg.OperationalError("simulated DDL error")

        if "FROM pg_database" in rendered:
            self._next_one = ("studyreg_ai",) if self.state.get("existing_db") else None
        elif "FROM pg_roles" in rendered:
            self._next_all = [(r,) for r in self.state.get("existing_roles", [])]
        elif "FROM pg_available_extensions" in rendered:
            self._next_one = ("1.0.0",) if self.state.get("vector_available", True) else None
        elif "FROM pg_extension" in rendered:
            self._next_one = ("1.0.0",) if self.state.get("vector_already_enabled") else None
        elif "FROM pg_authid" in rendered:
            self._next_all = [
                ("studyreg_app", True, False, False, False, False, True),
                ("studyreg_migrator", True, False, False, False, False, True),
            ]
        else:
            self._next_one = None
            self._next_all = []

    def fetchone(self) -> Any:
        return self._next_one

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._next_all


class _FakeConnection:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.state)


def test_dry_run_displays_plan_without_db_connection(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--dry-run prints planned operations, opens no connections, and runs no DDL."""
    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())

    def _forbid_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("psycopg.connect must not be called in --dry-run mode")

    monkeypatch.setattr(bootstrap_db.psycopg, "connect", _forbid_connect)

    exit_code = bootstrap_db.main(["--dry-run"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Planned PostgreSQL Bootstrap Operations:" in captured.out
    assert "[DRY-RUN]" in captured.out
    assert TEST_APP_PASS not in captured.out
    assert TEST_MIG_PASS not in captured.out


@pytest.mark.parametrize(
    "bad_app,bad_mig",
    [
        ("ENTER_APP_PASSWORD", TEST_MIG_PASS),
        (TEST_APP_PASS, "ENTER_MIGRATOR_PASSWORD"),
    ],
)
def test_refuses_placeholder_passwords(
    bad_app: str,
    bad_mig: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Script refuses placeholder app or migration passwords before connecting."""
    monkeypatch.setattr(
        bootstrap_db,
        "get_settings",
        lambda: _make_settings(app_pass=bad_app, mig_pass=bad_mig),
    )

    exit_code = bootstrap_db.main(["--dry-run"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "placeholder" in captured.err.lower()
    assert bad_app not in captured.err
    assert bad_mig not in captured.err


def test_requires_explicit_confirmation_before_getpass_or_ddl(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """User declining confirmation aborts before getpass or database connections."""
    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())
    monkeypatch.setattr("builtins.input", lambda _: "no")
    monkeypatch.setattr(
        bootstrap_db.getpass,
        "getpass",
        lambda _: (_ for _ in ()).throw(AssertionError("getpass must not run")),
    )
    monkeypatch.setattr(
        bootstrap_db.psycopg,
        "connect",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("connect must not run")),
    )

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "cancelled" in captured.err.lower()


def test_aborts_if_database_or_roles_already_exist(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Existing target database or roles stop execution before any DDL runs."""
    state: dict[str, Any] = {
        "existing_db": True,
        "existing_roles": ["studyreg_app"],
        "executed": [],
    }
    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(bootstrap_db.getpass, "getpass", lambda _: TEST_ADMIN_PASS)
    monkeypatch.setattr(bootstrap_db.psycopg, "connect", lambda *a, **kw: _FakeConnection(state))

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "aborted safely" in captured.err.lower()
    assert not any(
        "CREATE ROLE" in stmt or "CREATE DATABASE" in stmt for stmt, _ in state["executed"]
    )


def test_happy_path_privileges_and_secret_redaction(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Normal execution uses getpass, creates least-privilege grants, and leaks zero secrets."""
    state: dict[str, Any] = {"executed": []}
    getpass_prompts: list[str] = []

    def _fake_getpass(prompt: str) -> str:
        getpass_prompts.append(prompt)
        return TEST_ADMIN_PASS

    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(bootstrap_db.getpass, "getpass", _fake_getpass)
    monkeypatch.setattr(bootstrap_db.psycopg, "connect", lambda *a, **kw: _FakeConnection(state))

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert len(getpass_prompts) == 1

    sql_texts = [stmt for stmt, _ in state["executed"]]
    assert any(
        "CREATE SCHEMA" in stmt and "AUTHORIZATION" in stmt and "studyreg_migrator" in stmt
        for stmt in sql_texts
    )
    assert any("GRANT USAGE ON SCHEMA" in stmt and "studyreg_app" in stmt for stmt in sql_texts)
    assert not any(
        "GRANT CREATE ON SCHEMA" in stmt and "studyreg_app" in stmt for stmt in sql_texts
    )
    assert not any("GRANT ALL ON SCHEMA" in stmt and "studyreg_app" in stmt for stmt in sql_texts)

    for secret in (TEST_APP_PASS, TEST_MIG_PASS, TEST_ADMIN_PASS):
        assert secret not in captured.out
        assert secret not in captured.err

    non_create_role_sql = [stmt for stmt in sql_texts if not stmt.startswith("CREATE ROLE")]
    for secret in (TEST_APP_PASS, TEST_MIG_PASS, TEST_ADMIN_PASS):
        assert all(secret not in stmt for stmt in non_create_role_sql)
    assert all(TEST_ADMIN_PASS not in stmt for stmt in sql_texts)


def test_partial_failure_reports_stage_without_destructive_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Partial DDL failures are reported clearly without running DROP cleanup."""
    state: dict[str, Any] = {
        "executed": [],
        "fail_on_substring": "CREATE SCHEMA",
    }
    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(bootstrap_db.getpass, "getpass", lambda _: TEST_ADMIN_PASS)
    monkeypatch.setattr(bootstrap_db.psycopg, "connect", lambda *a, **kw: _FakeConnection(state))

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "database_ddl" in captured.err
    assert "No automatic rollback or destructive cleanup" in captured.err
    assert not any("DROP " in stmt for stmt, _ in state["executed"])
    for secret in (TEST_APP_PASS, TEST_MIG_PASS, TEST_ADMIN_PASS):
        assert secret not in captured.err


def test_create_role_uses_sql_literal_without_bind_placeholders_and_handles_special_chars(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CREATE ROLE uses sql.Literal (no $1/%s), escapes special chars, and quotes IDs."""
    app_pw = "O'Brien@study/reg#2026:pw"
    mig_pw = "Mig'Pass/with@special#chars:99"
    state: dict[str, Any] = {"executed": []}

    monkeypatch.setattr(
        bootstrap_db,
        "get_settings",
        lambda: _make_settings(app_pass=app_pw, mig_pass=mig_pw),
    )
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(bootstrap_db.getpass, "getpass", lambda _: TEST_ADMIN_PASS)
    monkeypatch.setattr(bootstrap_db.psycopg, "connect", lambda *a, **kw: _FakeConnection(state))

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 0

    create_role_calls = [
        (stmt, params) for stmt, params in state["executed"] if stmt.startswith("CREATE ROLE")
    ]
    assert len(create_role_calls) == 2

    for stmt, params in create_role_calls:
        assert params is None
        assert "%s" not in stmt
        assert "$1" not in stmt

    mig_stmt = create_role_calls[0][0]
    app_stmt = create_role_calls[1][0]
    assert '"studyreg_migrator"' in mig_stmt
    assert "'Mig''Pass/with@special#chars:99'" in mig_stmt
    assert '"studyreg_app"' in app_stmt
    assert "'O''Brien@study/reg#2026:pw'" in app_stmt

    db_stmt = next(stmt for stmt, _ in state["executed"] if stmt.startswith("CREATE DATABASE"))
    assert '"studyreg_ai"' in db_stmt
    assert '"studyreg_migrator"' in db_stmt

    schema_stmt = next(stmt for stmt, _ in state["executed"] if stmt.startswith("CREATE SCHEMA"))
    assert '"studyreg"' in schema_stmt
    assert '"studyreg_migrator"' in schema_stmt

    for secret in (app_pw, mig_pw, TEST_ADMIN_PASS):
        assert secret not in captured.out
        assert secret not in captured.err


def test_exception_message_redacts_secrets_from_pg_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Passwords never appear in stderr even if a database diagnostic message echoes text."""

    class _Diag:
        message_primary = f"syntax error near {TEST_APP_PASS}"

    class _LeakingError(psycopg.ProgrammingError):
        diag = _Diag()

    class _ExplodingCursor(_FakeCursor):
        def execute(self, query: Any, params: Any = None) -> None:
            rendered = query.as_string(None) if isinstance(query, sql.Composable) else str(query)
            self.state["executed"].append((rendered, params))
            if rendered.startswith("CREATE ROLE"):
                raise _LeakingError("raw error containing sensitive context")
            super().execute(query, params)

    class _ExplodingConn(_FakeConnection):
        def cursor(self) -> _ExplodingCursor:
            return _ExplodingCursor(self.state)

    state: dict[str, Any] = {"executed": []}
    monkeypatch.setattr(bootstrap_db, "get_settings", lambda: _make_settings())
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(bootstrap_db.getpass, "getpass", lambda _: TEST_ADMIN_PASS)
    monkeypatch.setattr(bootstrap_db.psycopg, "connect", lambda *a, **kw: _ExplodingConn(state))

    exit_code = bootstrap_db.main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "cluster_ddl" in captured.err
    assert TEST_APP_PASS not in captured.err
    assert TEST_APP_PASS not in captured.out
    assert "***" in captured.err
