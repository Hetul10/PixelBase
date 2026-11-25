"""
In-process sliding-window rate limiter and structured action logger (Packet I).

IMPORTANT DEPLOYMENT NOTE:
    ``InProcessRateLimiter`` stores sliding-window timestamps in local process
    memory protected by a ``threading.Lock``. Limits are strictly per-process
    and are NOT shared across multiple Uvicorn/Gunicorn workers or hosts.
    Replace the backend with shared storage (e.g., Redis) before deploying
    multiple API processes.

Structured action logging:
    Emits single-line JSON records on logger ``pixelbase.actions`` with
    request_id, action, actor_id, target, outcome, and latency_ms.
    Never logs tokens, captions, media bytes, original filenames, or storage
    credentials.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import TypeVar

from fastapi import Depends, HTTPException, Request

from app.core.config import settings
from app.users.models import User
from app.users.router import get_current_user

action_logger = logging.getLogger("pixelbase.actions")

T = TypeVar("T")


class InProcessRateLimiter:
    """
    Thread-safe per-process sliding-window limiter with independent user and
    IP buckets. Expired buckets are periodically removed to bound memory use.

    NOTE: Per-process only; must be backed by shared storage (e.g. Redis)
    before multi-process deployment.
    """

    def __init__(self, *, max_buckets: int = 100_000) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, int, str], deque[float]] = {}
        self._windows: dict[tuple[str, int, str], int] = {}
        self._last_prune = 0.0
        self._max_buckets = max_buckets

    def reset(self) -> None:
        """Clear all recorded hits (useful for test isolation)."""
        with self._lock:
            self._hits.clear()
            self._windows.clear()
            self._last_prune = 0.0

    def check(
        self,
        *,
        action: str,
        user_id: int,
        client_ip: str,
        limit: int,
        window_seconds: int,
    ) -> None:
        """
        Record a hit in independent user and IP buckets or raise HTTP 429 if
        either bucket has reached ``limit`` within ``window_seconds``.
        """
        if limit <= 0 or window_seconds <= 0:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for {action}; please try again later",
            )

        self._check_keys(
            [
                (f"{action}:user", user_id, ""),
                (f"{action}:ip", 0, client_ip),
            ],
            limit=limit,
            window_seconds=window_seconds,
            action=action,
        )

    def check_login(
        self,
        *,
        identifier: str,
        client_ip: str,
        ip_limit: int,
        identifier_limit: int,
        window_seconds: int,
    ) -> None:
        """Limit login attempts independently by source IP and account identifier."""
        self._check_keys(
            [
                ("auth.login.ip", 0, client_ip),
                ("auth.login.identifier", 0, identifier.casefold()),
            ],
            limit=min(ip_limit, identifier_limit),
            limits=(ip_limit, identifier_limit),
            window_seconds=window_seconds,
            action="auth.login",
        )

    def _check_keys(
        self,
        keys: list[tuple[str, int, str]],
        *,
        limit: int,
        limits: tuple[int, ...] | None = None,
        window_seconds: int,
        action: str,
    ) -> None:
        active_limits = limits or (limit,) * len(keys)
        if window_seconds <= 0 or any(value <= 0 for value in active_limits):
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for {action}; please try again later",
            )

        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            missing_count = sum(1 for key in keys if key not in self._hits)
            if len(self._hits) + missing_count > self._max_buckets:
                self._prune_locked(now, force=True)
                missing_count = sum(1 for key in keys if key not in self._hits)
                if len(self._hits) + missing_count > self._max_buckets:
                    raise HTTPException(status_code=429, detail="Rate limiter is at capacity")

            buckets = []
            for key in keys:
                bucket = self._hits.get(key)
                if bucket is None:
                    bucket = deque()
                    self._hits[key] = bucket
                self._windows[key] = window_seconds
                buckets.append(bucket)
                key_cutoff = now - window_seconds
                while bucket and bucket[0] <= key_cutoff:
                    bucket.popleft()
            if any(len(bucket) >= cap for bucket, cap in zip(buckets, active_limits)):
                self._remove_empty_buckets_locked(keys)
                raise HTTPException(
                    status_code=429,
                    detail=f"Rate limit exceeded for {action}; please try again later",
                )
            for bucket in buckets:
                bucket.append(now)

    def _remove_empty_buckets_locked(self, keys: list[tuple[str, int, str]]) -> None:
        for key in keys:
            if not self._hits.get(key):
                self._hits.pop(key, None)
                self._windows.pop(key, None)

    def _prune_locked(self, now: float, *, force: bool = False) -> None:
        if not force and now - self._last_prune < 10:
            return
        self._last_prune = now
        for key, bucket in list(self._hits.items()):
            cutoff = now - self._windows.get(key, 1)
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                self._hits.pop(key, None)
                self._windows.pop(key, None)


rate_limiter = InProcessRateLimiter()


def _limit_for_action(action: str) -> int:
    mapping = {
        "post.create": settings.rate_limit_post_create_max,
        "follow": settings.rate_limit_follow_max,
        "like": settings.rate_limit_like_max,
        "comment": settings.rate_limit_comment_max,
        "save": settings.rate_limit_save_max,
    }
    return mapping[action]


def get_client_ip(request: Request) -> str:
    """Extract client IP safely from the ASGI request."""
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def get_request_id(request: Request) -> str:
    """Read X-Request-ID header if short/safe, otherwise generate a request UUID."""
    raw = request.headers.get("X-Request-ID")
    if raw and 1 <= len(raw) <= 64 and raw.isascii() and "\n" not in raw and "\r" not in raw:
        return raw.strip() or uuid.uuid4().hex[:12]
    return uuid.uuid4().hex[:12]


def require_rate_limit(action: str) -> Callable[..., None]:
    """
    Return a FastAPI dependency that enforces the per-process rate limit for
    ``action`` independently by authenticated user and client IP.
    """

    def _dependency(
        request: Request,
        current_user: User = Depends(get_current_user),
    ) -> None:
        if not settings.rate_limit_enabled:
            return
        rate_limiter.check(
            action=action,
            user_id=current_user.id,
            client_ip=get_client_ip(request),
            limit=_limit_for_action(action),
            window_seconds=settings.rate_limit_window_seconds,
        )

    return _dependency


def log_action(
    *,
    action: str,
    outcome: str,
    actor_id: int | str | None = None,
    target: str | int | None = None,
    request_id: str | None = None,
    latency_ms: float | None = None,
    error_type: str | None = None,
) -> None:
    """
    Emit a structured JSON action log without sensitive fields (never logs
    tokens, captions, object bytes, original filenames, or storage credentials).
    """
    record: dict[str, object] = {
        "action": action,
        "outcome": outcome,
    }
    if request_id is not None:
        record["request_id"] = request_id
    if actor_id is not None:
        record["actor_id"] = actor_id
    if target is not None:
        record["target"] = str(target)
    if latency_ms is not None:
        record["latency_ms"] = round(latency_ms, 2)
    if error_type is not None:
        record["error_type"] = error_type

    action_logger.info(json.dumps(record, separators=(",", ":"), sort_keys=True))


def execute_logged_action(
    *,
    action: str,
    request: Request,
    actor_id: int,
    target: str | int | Callable[[T], str | int],
    fn: Callable[[], T],
) -> T:
    """
    Execute a route service call, measuring latency and emitting a structured
    action log for success or failure.
    """
    req_id = get_request_id(request)
    start = time.perf_counter()
    try:
        result = fn()
    except HTTPException as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        resolved_target = target if not callable(target) else None
        log_action(
            action=action,
            outcome=f"http_{exc.status_code}",
            actor_id=actor_id,
            target=resolved_target,
            request_id=req_id,
            latency_ms=elapsed_ms,
            error_type="HTTPException",
        )
        raise
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        resolved_target = target if not callable(target) else None
        log_action(
            action=action,
            outcome="error",
            actor_id=actor_id,
            target=resolved_target,
            request_id=req_id,
            latency_ms=elapsed_ms,
            error_type=type(exc).__name__,
        )
        raise

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    resolved_target = target(result) if callable(target) else target
    log_action(
        action=action,
        outcome="success",
        actor_id=actor_id,
        target=resolved_target,
        request_id=req_id,
        latency_ms=elapsed_ms,
    )
    return result
