"""
Database engine, session factory, and connection-pool helpers.

Design rules (Packet J):
- PostgreSQL  → bounded QueuePool with explicit pool_size / max_overflow /
                pool_timeout / pool_recycle / pool_pre_ping.
- SQLite      → StaticPool (or the caller's connect_args); no pool kwargs.
- check_database_connection() accepts an engine_override so tests inject their
  in-memory SQLite engine instead of touching the production database.
- get_db() closes its Session per request; it never disposes the pool.
- engine.dispose() is called only on controlled shutdown (see app/main.py).
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import QueuePool, StaticPool

from app.core.config import settings

logger = logging.getLogger("pixelbase.database")

# ---------------------------------------------------------------------------
# Engine factory
# ---------------------------------------------------------------------------

def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def _build_engine(database_url: str) -> Engine:
    """
    Return an SQLAlchemy Engine configured for the given URL.

    PostgreSQL: bounded QueuePool with settings from config.
    SQLite:     StaticPool with check_same_thread=False (test-safe).

    The database URL and credentials are never logged.
    """
    if _is_sqlite(database_url):
        return create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            hide_parameters=True,
        )

    # PostgreSQL (or any non-SQLite dialect)
    pool_kwargs: dict[str, Any] = {
        "poolclass": QueuePool,
        "pool_size": settings.database_pool_size,
        "max_overflow": settings.database_max_overflow,
        "pool_timeout": settings.database_pool_timeout_seconds,
        "pool_recycle": settings.database_pool_recycle_seconds,
        "pool_pre_ping": settings.database_pool_pre_ping,
        "hide_parameters": True,
    }
    logger.info(
        "Building PostgreSQL engine: pool_size=%d max_overflow=%d "
        "pool_timeout=%ds pool_recycle=%ds pool_pre_ping=%s",
        settings.database_pool_size,
        settings.database_max_overflow,
        settings.database_pool_timeout_seconds,
        settings.database_pool_recycle_seconds,
        settings.database_pool_pre_ping,
    )
    return create_engine(database_url, **pool_kwargs)


# Module-level application engine.  Tests that need an isolated engine should
# supply engine_override to check_database_connection() and override get_db()
# via app.dependency_overrides — they must NOT replace this module attribute.
engine: Engine = _build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

# ---------------------------------------------------------------------------
# ORM base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Readiness check
# ---------------------------------------------------------------------------


def check_database_connection(engine_override: Engine | None = None) -> dict[str, object]:
    """
    Acquire one connection from *engine_override* (or the module-level engine),
    execute ``SELECT 1``, release the connection, and return a dict of safe
    pool-status fields.

    Raises ``RuntimeError`` on any failure without exposing the DSN or
    credentials.  Callers (startup hooks, worker boot) should catch this and
    abort rather than serving requests.
    """
    target = engine_override if engine_override is not None else engine
    try:
        with target.connect() as conn:
            conn.execute(text("SELECT 1"))
        # QueuePool exposes pool.status(); StaticPool does not — handle both.
        pool = target.pool
        pool_status: dict[str, object] = {}
        if hasattr(pool, "size"):
            pool_status["pool_size"] = pool.size()
        if hasattr(pool, "checkedin"):
            pool_status["checked_in"] = pool.checkedin()
        if hasattr(pool, "checkedout"):
            pool_status["checked_out"] = pool.checkedout()
        if hasattr(pool, "overflow"):
            pool_status["overflow"] = pool.overflow()
        logger.info("Database readiness check passed. Pool status: %s", pool_status)
        return pool_status
    except SQLAlchemyError as exc:
        # Log a generic failure message; never log the DSN, credentials, or
        # the full exception repr which may contain the connection string.
        logger.error(
            "Database readiness check failed: %s",
            type(exc).__name__,
        )
        raise RuntimeError(
            "Database readiness check failed. "
            "Inspect server logs for details."
        ) from exc


# ---------------------------------------------------------------------------
# Request-scoped session dependency
# ---------------------------------------------------------------------------


def get_db() -> Generator[Session, None, None]:
    """
    FastAPI dependency that yields one SQLAlchemy Session per request and
    closes it in the ``finally`` block so the connection returns to the pool.
    This function never disposes the pool.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
