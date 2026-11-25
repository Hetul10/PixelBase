import logging
from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/logs", tags=["logging"])
logger = logging.getLogger("pixelbase.frontend")

from app.core.rate_limit import InProcessRateLimiter

_log_limiter = InProcessRateLimiter()


class FrontendLog(BaseModel):
    level: Literal["debug", "info", "warning", "error"]
    message: str = Field(min_length=1, max_length=1000)
    context: dict[str, str] = Field(default_factory=dict, max_length=20)


@router.post("/frontend", status_code=status.HTTP_204_NO_CONTENT)
def receive_frontend_log(payload: FrontendLog, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    _log_limiter.check(action="frontend.log", user_id=hash(client_ip),
                       client_ip=client_ip,
                       limit=30, window_seconds=60)
    # Frontend logs are intentionally kept in a separate file by this logger name.
    log_method = getattr(logger, payload.level, logger.info)
    # Ignore arbitrary client context, which could contain credentials or PII.
    message = " ".join(payload.message.split())[:1000]
    log_method("%s", message)
