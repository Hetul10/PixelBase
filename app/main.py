from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging_config import configure_logging, get_logger
from app.core.storage import seed_default_avatars
from app.core.log_router import router as log_router
from app.users import models  # noqa: F401
from app.users.router import router as users_router
from app.users.profile_router import router as profile_router

configure_logging()
logger = get_logger("pixelbase.storage")
app = FastAPI(title="PixelBase API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(users_router)
app.include_router(profile_router)
app.include_router(log_router)


@app.on_event("startup")
def seed_storage_defaults():
    try:
        seed_default_avatars()
    except Exception as exc:  # MinIO may be started after the API during local setup.
        logger.warning("Could not seed default avatars: %s", exc)


@app.get("/health")
def health_check():
    return {"status": "ok"}
