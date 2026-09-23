import logging
from typing import Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/logs", tags=["logging"])
logger = logging.getLogger("pixelbase.frontend")


class FrontendLog(BaseModel):
    level: Literal["debug", "info", "warning", "error"]
    message: str = Field(min_length=1, max_length=1000)
    context: dict[str, str] = Field(default_factory=dict)


@router.post("/frontend", status_code=status.HTTP_204_NO_CONTENT)
def receive_frontend_log(payload: FrontendLog):
    # Frontend logs are intentionally kept in a separate file by this logger name.
    log_method = getattr(logger, payload.level, logger.info)
    context = " ".join(f"{key}={value}" for key, value in payload.context.items())
    log_method("%s%s", payload.message, f" | {context}" if context else "")
