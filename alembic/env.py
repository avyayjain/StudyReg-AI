"""Alembic migration environment for StudyReg AI.

Security & architecture guarantees:
- Connects exclusively with migration role credentials (`MIGRATION_USER` / `MIGRATION_PASS`)
  from centralized Pydantic Settings (`get_settings()`), never runtime `DATABASE_USER` or
  PostgreSQL superuser `postgres`.
- Passes SQLAlchemy `URL` objects directly to `create_engine` (never storing raw credentials
  in `alembic.ini` or `config.set_main_option`).
- Targets and stores `alembic_version` inside the configured application schema (`studyreg`),
  ignoring objects in unrelated schemas (such as `pgvector` types in `public`).
"""

from __future__ import annotations

from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import Engine, create_engine, pool
from sqlalchemy.exc import SQLAlchemyError

import studyreg.models  # noqa: F401  # Registers all future ORM models onto Base.metadata.
from studyreg.config import Settings, get_settings
from studyreg.db.base import Base

target_metadata = Base.metadata


def make_schema_filter(application_schema: str):
    """Restrict Alembic autogenerate inspection to the application schema."""

    def include_name(
        name: str | None,
        type_: str,
        parent_names: dict[str, str | None],
    ) -> bool:
        if type_ == "schema":
            return name == application_schema
        return True

    return include_name


def build_migration_engine(settings: Settings) -> Engine:
    """Create a synchronous SQLAlchemy engine using dedicated migration credentials."""
    migration_url = settings.get_sqlalchemy_url(for_migration=True)
    return create_engine(
        migration_url,
        poolclass=pool.NullPool,
        echo=False,
        # Keep default_schema_name='public' so Alembic reflects schema='studyreg' explicitly.
        connect_args={"options": "-csearch_path=public"},
    )


def get_configure_kwargs(settings: Settings) -> dict[str, Any]:
    """Return shared Alembic EnvironmentContext configuration options."""
    schema = settings.DATABASE_SCHEMA
    return {
        "target_metadata": target_metadata,
        "version_table_schema": schema,
        "include_schemas": True,
        "include_name": make_schema_filter(schema),
        "compare_type": True,
        "compare_server_default": True,
    }


def _attach_runtime_attributes(cfg: Settings) -> None:
    if _has_alembic_context():
        context.config.attributes["studyreg_runtime_role"] = cfg.DATABASE_USER
        context.config.attributes["studyreg_application_schema"] = cfg.DATABASE_SCHEMA


def run_migrations_offline(settings: Settings | None = None) -> None:
    """Run migrations in 'offline' mode without a live database connection."""
    cfg = settings or get_settings()
    _attach_runtime_attributes(cfg)
    # Offline mode only needs the dialect and redacted connection metadata.
    offline_url = cfg.get_sqlalchemy_url(for_migration=True).render_as_string(hide_password=True)
    context.configure(
        url=offline_url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **get_configure_kwargs(cfg),
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online(settings: Settings | None = None) -> None:
    """Run migrations in 'online' mode using the dedicated synchronous migration engine."""
    cfg = settings or get_settings()
    _attach_runtime_attributes(cfg)
    connectable = build_migration_engine(cfg)

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                **get_configure_kwargs(cfg),
            )
            with context.begin_transaction():
                context.run_migrations()
    except SQLAlchemyError as exc:
        raise RuntimeError(
            f"Alembic migration failed ({type(exc).__name__}); inspect database state and logs."
        ) from None
    finally:
        connectable.dispose()


def _has_alembic_context() -> bool:
    try:
        _ = context.config
        return True
    except AttributeError:
        return False


def main() -> None:
    """Entry point invoked when Alembic runs this environment script."""
    if context.config.config_file_name is not None:
        fileConfig(context.config.config_file_name, disable_existing_loggers=False)

    settings = get_settings()
    if context.is_offline_mode():
        run_migrations_offline(settings)
    else:
        run_migrations_online(settings)


if _has_alembic_context():
    main()
