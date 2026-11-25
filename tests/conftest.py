"""
Test fixtures for the PixelBase test suite.

Packet J requirements:
- TestClient startup must NEVER probe the developer/production database.
- The startup readiness check is disabled via settings override so the app
  does not need a live PostgreSQL connection during tests.
- Tests that want to exercise check_database_connection() supply their own
  SQLite engine via engine_override; they do not rely on the module-level
  production engine.
"""

import os

# Keep tests independent of a developer's ignored .env file. These values are
# test-only and must never be used to run the application outside the suite.
os.environ.setdefault("JWT_SECRET", "test-only-signing-secret-0123456789abcdef")
os.environ.setdefault("MINIO_ACCESS_KEY", "test-only-access")
os.environ.setdefault("MINIO_SECRET_KEY", "test-only-secret")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.rate_limit import rate_limiter
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    rate_limiter.reset()
    # ------------------------------------------------------------------
    # 1. Build an isolated in-memory SQLite engine for this test.
    # ------------------------------------------------------------------
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(test_engine)

    # ------------------------------------------------------------------
    # 2. Override the DB session dependency so every request uses the
    #    isolated engine, not the production one.
    # ------------------------------------------------------------------
    def override_get_db():
        with TestingSessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db

    # ------------------------------------------------------------------
    # 3. Disable the startup readiness check so TestClient never touches
    #    the configured (development/production) database URL.
    #    We patch the settings attribute that the lifespan handler reads.
    # ------------------------------------------------------------------
    monkeypatch.setattr("app.main.settings", _patched_settings())

    # ------------------------------------------------------------------
    # 4. Run the TestClient (triggers lifespan startup/shutdown).
    # ------------------------------------------------------------------
    with TestClient(app) as test_client:
        yield test_client

    rate_limiter.reset()
    app.dependency_overrides.clear()
    Base.metadata.drop_all(test_engine)


def _patched_settings():
    """Return a copy of settings with database_startup_check=False."""
    from app.core.config import settings
    # pydantic-settings models are immutable by default; use model_copy.
    return settings.model_copy(update={"database_startup_check": False})
