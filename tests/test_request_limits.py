from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.request_limits import UploadLimitMiddleware


def test_upload_body_limit_is_checked_before_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "post_max_upload_bytes", 16)
    app = FastAPI()
    app.add_middleware(UploadLimitMiddleware)
    called = []

    @app.post("/api/v1/posts")
    async def upload(request: Request):
        called.append(True)
        return {"size": len(await request.body())}

    with TestClient(app) as client:
        response = client.post("/api/v1/posts", content=b"x" * (1024 * 1024 + 17))
        assert response.status_code == 413
        assert not called
        response = client.post("/api/v1/posts", content=b"small")
        assert response.json() == {"size": 5}


def test_frontend_log_body_is_bounded():
    app = FastAPI()
    app.add_middleware(UploadLimitMiddleware)

    @app.post("/api/v1/logs/frontend")
    async def log():
        return {"ok": True}

    with TestClient(app) as client:
        assert client.post("/api/v1/logs/frontend", content=b"x" * 16385).status_code == 413
