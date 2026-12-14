"""Interactive PostgreSQL 15 + pgvector bootstrap script for StudyReg AI.

Run manually by an administrator:
    .\\.venv\\Scripts\\python.exe scripts\\bootstrap_db.py --dry-run
    .\\.venv\\Scripts\\python.exe scripts\\bootstrap_db.py

Security properties:
- Supports `--dry-run` with zero database connections and zero DDL execution.
- Never reads or stores `DATABASE_ADMIN_PASS` in `.env`.
- Requests the PostgreSQL superuser password interactively via `getpass`.
- Refuses to proceed if `.env` still contains placeholder passwords.
- Stops cleanly without overwriting if roles, database, or extension already exist.
- Displays planned operations and requires explicit confirmation before any DDL.
- Reports partial failures cleanly without destructive automatic cleanup.
- Never prints passwords, password hashes, or connection strings.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Sequence

import psycopg
from psycopg import sql

from studyreg.config import Settings, get_settings
from studyreg.config.settings import _contains_placeholder


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the PostgreSQL bootstrap script."""
    parser = argparse.ArgumentParser(
        description="Bootstrap PostgreSQL 15 + pgvector for StudyReg AI."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration and display planned operations without executing DDL.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def print_planned_operations(settings: Settings) -> None:
    """Display a secret-free summary of planned PostgreSQL bootstrap operations."""
    app_user = settings.DATABASE_USER
    mig_user = settings.MIGRATION_USER
    db_name = settings.DATABASE_DB
    schema_name = settings.DATABASE_SCHEMA

    print("Planned PostgreSQL Bootstrap Operations:")
    print(f"  - Target server: {settings.DATABASE_HOST}:{settings.DATABASE_PORT}")
    print(
        f"  - Create migration role '{mig_user}' "
        "(LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOBYPASSRLS)"
    )
    print(
        f"  - Create runtime app role '{app_user}' "
        "(LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOBYPASSRLS)"
    )
    print(f"  - Create database '{db_name}' owned by '{mig_user}' (UTF8, template0)")
    print(f"  - Restrict database CONNECT on '{db_name}' to '{mig_user}' and '{app_user}'")
    print("  - Enable 'vector' extension in schema 'public' and revoke PUBLIC CREATE on 'public'")
    print(f"  - Create schema '{schema_name}' owned by '{mig_user}' (migration role)")
    print(
        f"  - Grant '{app_user}' USAGE on '{schema_name}' and default DML privileges only "
        "(no schema CREATE or table ownership)"
    )
    print(f"  - Set search_path = '{schema_name}, public' for both roles in '{db_name}'")


def _confirm_execution() -> bool:
    response = input("Proceed with PostgreSQL bootstrap? Type 'yes' to continue: ")
    return response.strip().lower() == "yes"


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()

    app_user = settings.DATABASE_USER
    app_pass = settings.DATABASE_PASS.get_secret_value()
    mig_user = settings.MIGRATION_USER
    mig_pass = settings.MIGRATION_PASS.get_secret_value()
    db_name = settings.DATABASE_DB
    schema_name = settings.DATABASE_SCHEMA

    if _contains_placeholder(app_pass) or _contains_placeholder(mig_pass):
        print(
            "Error: .env still contains placeholder database passwords. "
            "Set distinct strong values for DATABASE_PASS and MIGRATION_PASS in .env first.",
            file=sys.stderr,
        )
        return 1

    print_planned_operations(settings)

    if args.dry_run:
        print("[DRY-RUN] No database connections opened and no DDL statements executed.")
        return 0

    if not _confirm_execution():
        print("Bootstrap cancelled by user before any DDL.", file=sys.stderr)
        return 1

    admin_password = getpass.getpass("PostgreSQL superuser (postgres) password: ")
    if not admin_password:
        print("Error: Empty superuser password provided.", file=sys.stderr)
        return 1

    stage = "precheck"
    try:
        with psycopg.connect(
            host=settings.DATABASE_HOST,
            port=settings.DATABASE_PORT,
            dbname="postgres",
            user="postgres",
            password=admin_password,
            autocommit=True,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT datname FROM pg_database WHERE datname = %s;", (db_name,))
                existing_db = cur.fetchone()
                cur.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s);",
                    ([app_user, mig_user],),
                )
                existing_roles = [row[0] for row in cur.fetchall()]

                if existing_db or existing_roles:
                    print(
                        f"Bootstrap aborted safely: existing objects found "
                        f"(database={bool(existing_db)}, roles={existing_roles}). "
                        "No existing objects were modified.",
                        file=sys.stderr,
                    )
                    return 1

                cur.execute(
                    "SELECT default_version FROM pg_available_extensions WHERE name = 'vector';"
                )
                ext_row = cur.fetchone()
                if not ext_row:
                    print(
                        "Error: pgvector extension is not available on this server.",
                        file=sys.stderr,
                    )
                    return 1
                print(f"Verified pgvector available version: {ext_row[0]}")

                stage = "cluster_ddl"
                for role_name, role_pass in ((mig_user, mig_pass), (app_user, app_pass)):
                    statement = sql.SQL(
                        "CREATE ROLE {} WITH LOGIN PASSWORD {} "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;"
                    ).format(
                        sql.Identifier(role_name),
                        sql.Literal(role_pass),
                    )
                    cur.execute(statement)

                cur.execute(
                    sql.SQL(
                        "CREATE DATABASE {} WITH OWNER = {} ENCODING = 'UTF8' TEMPLATE = template0;"
                    ).format(sql.Identifier(db_name), sql.Identifier(mig_user))
                )
                cur.execute(
                    sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC;").format(
                        sql.Identifier(db_name)
                    )
                )
                cur.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO {};").format(
                        sql.Identifier(db_name), sql.Identifier(mig_user)
                    )
                )
                cur.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO {};").format(
                        sql.Identifier(db_name), sql.Identifier(app_user)
                    )
                )

        stage = "database_ddl"
        with psycopg.connect(
            host=settings.DATABASE_HOST,
            port=settings.DATABASE_PORT,
            dbname=db_name,
            user="postgres",
            password=admin_password,
            autocommit=True,
        ) as db_conn:
            with db_conn.cursor() as cur:
                cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector';")
                if cur.fetchone() is not None:
                    print(
                        "Error: vector extension is already enabled unexpectedly.",
                        file=sys.stderr,
                    )
                    return 1

                cur.execute("CREATE EXTENSION vector WITH SCHEMA public;")
                cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC;")
                cur.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA public TO {};").format(sql.Identifier(mig_user))
                )
                cur.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA public TO {};").format(sql.Identifier(app_user))
                )
                cur.execute(
                    sql.SQL("CREATE SCHEMA {} AUTHORIZATION {};").format(
                        sql.Identifier(schema_name), sql.Identifier(mig_user)
                    )
                )
                cur.execute(
                    sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC;").format(
                        sql.Identifier(schema_name)
                    )
                )
                cur.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA {} TO {};").format(
                        sql.Identifier(schema_name), sql.Identifier(app_user)
                    )
                )
                for role_name in (mig_user, app_user):
                    cur.execute(
                        sql.SQL(
                            "ALTER ROLE {} IN DATABASE {} SET search_path = {}, public;"
                        ).format(
                            sql.Identifier(role_name),
                            sql.Identifier(db_name),
                            sql.Identifier(schema_name),
                        )
                    )
                cur.execute(
                    sql.SQL(
                        "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} "
                        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {};"
                    ).format(
                        sql.Identifier(mig_user),
                        sql.Identifier(schema_name),
                        sql.Identifier(app_user),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} "
                        "GRANT USAGE, SELECT ON SEQUENCES TO {};"
                    ).format(
                        sql.Identifier(mig_user),
                        sql.Identifier(schema_name),
                        sql.Identifier(app_user),
                    )
                )

                stage = "verification"
                # Read-only verification summary (no passwords or hashes)
                cur.execute(
                    """
                    SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                           rolbypassrls, (rolpassword IS NOT NULL) AS password_configured
                    FROM pg_authid
                    WHERE rolname = ANY(%s)
                    ORDER BY rolname;
                    """,
                    ([app_user, mig_user],),
                )
                for row in cur.fetchall():
                    print(
                        f"Role {row[0]}: login={row[1]}, super={row[2]}, createdb={row[3]}, "
                        f"createrole={row[4]}, bypassrls={row[5]}, password_configured={row[6]}"
                    )
    except psycopg.Error as exc:
        primary_msg = getattr(getattr(exc, "diag", None), "message_primary", None)
        safe_detail = primary_msg or "database operation failed"
        for secret in (app_pass, mig_pass, admin_password):
            if secret:
                safe_detail = safe_detail.replace(secret, "***")
        print(
            f"Bootstrap failed during stage '{stage}' ({type(exc).__name__}): {safe_detail}. "
            "No automatic rollback or destructive cleanup was performed; "
            "inspect PostgreSQL state manually.",
            file=sys.stderr,
        )
        return 1

    print(f"PostgreSQL bootstrap completed for database '{db_name}' (schema '{schema_name}').")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
