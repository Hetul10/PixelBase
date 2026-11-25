"""Bound selected request bodies before parsing consumes disk or memory."""

import asyncio

from starlette.responses import JSONResponse

from app.core.config import settings


class UploadLimitMiddleware:
    def __init__(self, app):
        self.app = app
        # Each API process has its own limit; configure the proxy as well.
        self.slots = asyncio.Semaphore(4)

    async def __call__(self, scope, receive, send):
        paths = {
            "/api/v1/posts", "/api/v1/profile/avatar", "/api/v1/logs/frontend",
            "/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/refresh",
        }
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in paths:
            await self.app(scope, receive, send)
            return

        # Account for multipart headers and small form fields.
        if scope["path"] == "/api/v1/logs/frontend":
            limit = 16 * 1024
        elif scope["path"].startswith("/api/v1/auth/"):
            limit = 64 * 1024
        else:
            limit = settings.post_max_upload_bytes + 1024 * 1024
        async with self.slots:
            headers = dict(scope.get("headers", []))
            try:
                content_length = int(headers.get(b"content-length", b"0"))
            except ValueError:
                await JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)(scope, receive, send)
                return
            if content_length < 0 or content_length > limit:
                await JSONResponse({"detail": "Request body too large"}, status_code=413)(scope, receive, send)
                return
            chunks = []
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                if message["type"] != "http.request":
                    continue
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > limit:
                    await JSONResponse({"detail": "Request body too large"}, status_code=413)(scope, receive, send)
                    return
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            body = b"".join(chunks)
            delivered = False

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            await self.app(scope, replay, send)
