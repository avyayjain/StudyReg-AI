"""Runtime SQLAlchemy 2.x engine factory and explicit session lifecycle management.

Transaction ownership guide for future service-layer modules:
- FastAPI route handlers inject `session: Session = Depends(get_db_session)`.
- Background workers or CLI scripts use `with db_session() as session:`.
- Neither helper commits automatically: write services must explicitly call
  `session.commit()` after completing a unit of work.
- Read-only services execute queries without committing; exiting the context
  closes the session cleanly and returns the connection to the pool.
- Any unhandled exception automatically triggers `session.rollback()` before
  re-raising, followed by `session.close()`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from studyreg.config import Settings, get_settings


def create_db_engine(settings: Settings | None = None) -> Engine:
    """Build a configured SQLAlchemy 2.x Engine using runtime app credentials only."""
    cfg = settings or get_settings()
    runtime_url = cfg.get_sqlalchemy_url(for_migration=False)

    return create_engine(
        runtime_url,
        pool_pre_ping=True,
        pool_size=cfg.DB_POOL_SIZE,
        max_overflow=cfg.DB_MAX_OVERFLOW,
        pool_timeout=cfg.DB_POOL_TIMEOUT,
        pool_recycle=cfg.DB_POOL_RECYCLE,
        echo=False,
        hide_parameters=True,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the cached runtime SQLAlchemy Engine singleton (created lazily)."""
    return create_db_engine()


def create_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Create a SQLAlchemy 2.x sessionmaker bound to the runtime engine."""
    target_engine = engine if engine is not None else get_engine()
    return sessionmaker(
        bind=target_engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return the cached runtime sessionmaker singleton (created lazily)."""
    return create_session_factory()


def dispose_engine() -> None:
    """Dispose the cached runtime engine if initialized and clear cached factories."""
    get_session_factory.cache_clear()
    if get_engine.cache_info().currsize > 0:
        engine = get_engine()
        engine.dispose()
    get_engine.cache_clear()


@contextmanager
def db_session(factory: sessionmaker[Session] | None = None) -> Iterator[Session]:
    """Yield a SQLAlchemy Session with guaranteed rollback-on-error and close."""
    session_factory = factory if factory is not None else get_session_factory()
    session = session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db_session() -> Iterator[Session]:
    """FastAPI dependency yielding a runtime database Session per request."""
    with db_session() as session:
        yield session
