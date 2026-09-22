from fastapi import FastAPI

from app.users import models  # noqa: F401
from app.users.router import router as users_router

app = FastAPI(title="PixelBase API", version="0.1.0")
app.include_router(users_router)


@app.get("/health")
def health_check():
    return {"status": "ok"}
