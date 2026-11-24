"""
Outbox worker runner and dispatcher (Packet D).

Runs independently of FastAPI:
- Verifies database readiness via ``check_database_connection()`` before polling.
- Claims only supported event types (``post.media_process_requested`` in Packet D)
  so future event types such as ``follow.created``, ``post.liked``,
  ``comment.created``, or ``post.media_cleanup_requested`` remain untouched.
- Supports single-shot ``run_once()`` and interruptible polling ``run_worker()``.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from datetime import datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.activity.models import OutboxEvent
from app.activity.service import claim_next_event
from app.core.database import SessionLocal, check_database_connection
from app.posts.processing_service import (
    EVENT_MEDIA_CLEANUP_REQUESTED,
    EVENT_MEDIA_PROCESS_REQUESTED,
    process_cleanup_event,
    process_media_event,
)

logger = logging.getLogger("pixelbase.worker")

SUPPORTED_EVENT_TYPES: tuple[str, ...] = (
    EVENT_MEDIA_PROCESS_REQUESTED,
    EVENT_MEDIA_CLEANUP_REQUESTED,
)


def generate_worker_id() -> str:
    """Return a unique identifier for a worker process/instance."""
    host = socket.gethostname() or "worker"
    return f"{host}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def dispatch_event(
    session_factory: sessionmaker[Session],
    event: OutboxEvent,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    """Route a claimed OutboxEvent to its domain handler."""
    if event.event_type == EVENT_MEDIA_PROCESS_REQUESTED:
        return process_media_event(
            session_factory,
            event,
            worker_id=worker_id,
            now=now,
        )
    if event.event_type == EVENT_MEDIA_CLEANUP_REQUESTED:
        return process_cleanup_event(
            session_factory,
            event,
            worker_id=worker_id,
            now=now,
        )

    logger.warning(
        "Ignoring unsupported outbox event_type=%s event_id=%d",
        event.event_type,
        event.id,
    )
    return False


def run_once(
    *,
    session_factory: sessionmaker[Session] | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """
    Claim and process at most one due supported outbox event.

    Returns True if an event was claimed (and handled), or False if the queue
    had no eligible supported work.
    """
    factory = session_factory or SessionLocal
    resolved_worker_id = worker_id or generate_worker_id()

    with factory() as db:
        event = claim_next_event(
            db,
            worker_id=resolved_worker_id,
            now=now,
            event_types=SUPPORTED_EVENT_TYPES,
        )

    if event is None:
        return False

    dispatch_event(factory, event, worker_id=resolved_worker_id, now=now)
    return True


def run_worker(
    *,
    once: bool = False,
    poll_interval_seconds: float = 1.0,
    max_iterations: int | None = None,
    engine_override: Engine | None = None,
    session_factory: sessionmaker[Session] | None = None,
    worker_id: str | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    """
    Verify database readiness and poll the outbox queue.

    Parameters
    ----------
    once :
        If True, claim and process at most one event, then return immediately.
    poll_interval_seconds :
        Sleep duration when the queue has no eligible work.
    max_iterations :
        Optional cap on loop iterations (primarily for deterministic tests).
    engine_override :
        Optional SQLAlchemy Engine passed to ``check_database_connection()`` and
        used to build a session factory when ``session_factory`` is omitted.
    session_factory :
        Optional sessionmaker override for tests.
    worker_id :
        Optional explicit worker identifier.
    stop_event :
        Optional threading.Event to signal clean shutdown.

    Returns
    -------
    int
        Total number of claimed events processed before exiting.
    """
    check_database_connection(engine_override=engine_override)

    if session_factory is not None:
        factory = session_factory
    elif engine_override is not None:
        factory = sessionmaker(bind=engine_override, autoflush=False, autocommit=False)
    else:
        factory = SessionLocal

    resolved_worker_id = worker_id or generate_worker_id()
    stopper = stop_event or threading.Event()
    processed_count = 0
    iterations = 0

    logger.info("Worker started worker_id=%s once=%s", resolved_worker_id, once)

    if once:
        if run_once(session_factory=factory, worker_id=resolved_worker_id):
            processed_count += 1
        return processed_count

    while not stopper.is_set():
        if max_iterations is not None and iterations >= max_iterations:
            break
        iterations += 1

        claimed = run_once(session_factory=factory, worker_id=resolved_worker_id)
        if claimed:
            processed_count += 1
            continue

        stopper.wait(timeout=max(0.0, poll_interval_seconds))

    logger.info(
        "Worker stopped worker_id=%s processed=%d",
        resolved_worker_id,
        processed_count,
    )
    return processed_count
