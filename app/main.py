from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.logging_config import configure_logging
from app.core.log_router import router as log_router
from app.users import models  # noqa: F401
from app.users.router import router as users_router
from app.users.profile_router import UPLOAD_DIR, router as profile_router

configure_logging()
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
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR.parent), name="uploads")
app.include_router(log_router)


@app.get("/health")
def health_check():
    return {"status": "ok"}
