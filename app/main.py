from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.database import check_database_connection, engine
from app.core.logging_config import configure_logging, get_logger
from app.core.storage import seed_default_avatars
from app.core.log_router import router as log_router
from app.core.request_limits import UploadLimitMiddleware
from app.users import models  # noqa: F401
from app.posts import models as posts_models  # noqa: F401
from app.social import models as social_models  # noqa: F401
from app.activity import models as activity_models  # noqa: F401
from app.users.router import router as users_router
from app.users.profile_router import router as profile_router
from app.posts.router import router as posts_router
from app.posts.media_router import router as media_router
from app.social.router import router as social_router

configure_logging()
logger = get_logger("pixelbase.startup")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    # ------------------------------------------------------------------ #
    # Startup                                                              #
    # ------------------------------------------------------------------ #

    # 1. Database readiness (skipped when database_startup_check is False,
    #    which the test fixture sets to prevent probing the real database).
    if settings.database_startup_check:
        try:
            check_database_connection()
        except RuntimeError as exc:
            # Fail fast: do not accept requests if the database is unreachable.
            logger.critical("Startup aborted: %s", exc)
            raise

    # 2. Seed MinIO default avatars (best-effort; MinIO may start after the API
    #    during local development).
    try:
        seed_default_avatars()
    except Exception as exc:
        logger.warning("Could not seed default avatars: %s", exc)

    yield  # Application is ready and serving requests.

    # ------------------------------------------------------------------ #
    # Shutdown                                                             #
    # ------------------------------------------------------------------ #

    # Dispose idle pool connections so the process exits cleanly.
    engine.dispose()
    logger.info("Database engine disposed on shutdown.")


app = FastAPI(title="PixelBase API", version="0.1.0", lifespan=lifespan)
app.add_middleware(UploadLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(users_router)
app.include_router(profile_router)
app.include_router(posts_router)
app.include_router(media_router)
app.include_router(social_router)
app.include_router(log_router)


@app.get("/health")
def health_check():
    return {"status": "ok"}
