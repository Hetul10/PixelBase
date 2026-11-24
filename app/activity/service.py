"""
Durable transactional outbox repository (Packet D).

Responsibilities:
- Enqueue outbox events inside the caller's existing transaction (never commits).
- Claim due pending events or expired processing leases atomically:
    * PostgreSQL: SELECT ... FOR UPDATE SKIP LOCKED
    * SQLite / tests: serialized in-process lock + conditional UPDATE
- Renew active worker leases only while locked_by still matches worker_id.
- Transition events to completed, pending (retry with bounded exponential backoff),
  or failed (terminal) with sanitized error messages.

All timestamps are normalized to UTC-aware datetimes.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import Select, and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.activity.models import OutboxEvent
from app.core.config import settings

logger = logging.getLogger("pixelbase.outbox")

# SQLite does not support FOR UPDATE SKIP LOCKED; serialize claim transactions
# across threads sharing an in-memory or file-based SQLite database.
_sqlite_claim_lock = threading.Lock()

# Scrub patterns used as a defense-in-depth safeguard on error strings.
_URL_CREDS_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+")
_KEY_PATH_RE = re.compile(r"(?:uploads|posts)/[^\s'\"]+")


def utc_now() -> datetime:
    """Return the current UTC-aware datetime."""
    return datetime.now(timezone.utc)


def as_utc(dt: datetime | None) -> datetime:
    """Normalize a datetime to UTC-aware (defaulting to current UTC time)."""
    if dt is None:
        return utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_backoff_seconds(attempts: int) -> int:
    """
    Compute bounded exponential backoff in seconds for a retryable failure.

    Attempt 1 -> initial (default 5s)
    Attempt 2 -> 10s
    Attempt 3 -> 20s
    ... capped at settings.post_worker_backoff_cap_seconds (default 300s).
    """
    initial = max(1, settings.post_worker_backoff_initial_seconds)
    cap = max(initial, settings.post_worker_backoff_cap_seconds)
    exponent = max(0, attempts - 1)
    delay = initial * (2**exponent)
    return min(delay, cap)


def sanitize_error(error: BaseException | str) -> str:
    """
    Produce a safe, bounded error description for ``outbox_events.last_error``.

    Never includes media bytes, object keys, bucket names, credentials, tokens,
    DSNs, or user captions.
    """
    if isinstance(error, BaseException):
        exc_name = type(error).__name__
        if isinstance(error, ClientError):
            code = (
                error.response.get("Error", {}).get("Code", "Unknown")
                if hasattr(error, "response") and isinstance(error.response, dict)
                else "Unknown"
            )
            return f"StorageClientError: {code}"[:255]
        if isinstance(error, BotoCoreError):
            return f"StorageTransportError: {exc_name}"[:255]
        if isinstance(error, SQLAlchemyError):
            return f"DatabaseError: {exc_name}"[:255]
        if exc_name == "StorageObjectTooLargeError":
            return "StorageObjectTooLargeError: object exceeds maximum upload size"
        if exc_name == "ImageTooLargeError":
            return "ImageTooLargeError: image exceeds size or dimension limits"
        if exc_name == "ImageValidationError":
            return "ImageValidationError: invalid or unsupported image"
        return f"{exc_name}: processing failed"[:255]

    cleaned = _URL_CREDS_RE.sub("[redacted-url]", str(error))
    cleaned = _KEY_PATH_RE.sub("[redacted-key]", cleaned)
    cleaned = " ".join(cleaned.split())
    return (cleaned or "processing failed")[:255]


def enqueue_event(
    db: Session,
    event_type: str,
    aggregate_type: str,
    aggregate_id: int,
    payload: dict[str, Any] | None = None,
    *,
    available_at: datetime | None = None,
) -> OutboxEvent:
    """
    Stage a new OutboxEvent in ``db`` without committing.

    The caller's service transaction owns the commit so the domain write and
    its outbox event succeed or roll back atomically.
    """
    event = OutboxEvent(
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload_json=payload,
        status="pending",
        attempts=0,
        available_at=as_utc(available_at),
    )
    db.add(event)
    return event


def _eligibility_clause(
    current_time: datetime,
    event_types: Sequence[str] | None = None,
):
    due_pending = and_(
        OutboxEvent.status == "pending",
        OutboxEvent.available_at <= current_time,
    )
    expired_processing = and_(
        OutboxEvent.status == "processing",
        OutboxEvent.lease_expires_at.is_not(None),
        OutboxEvent.lease_expires_at <= current_time,
    )
    clause = or_(due_pending, expired_processing)
    if event_types is not None:
        clause = and_(clause, OutboxEvent.event_type.in_(list(event_types)))
    return clause


def build_claim_query(
    *,
    now: datetime,
    event_types: Sequence[str] | None = None,
    for_update_skip_locked: bool = False,
) -> Select[tuple[OutboxEvent]]:
    """
    Build the outbox claim SELECT query.

    Exposed for dialect verification in tests (PostgreSQL emits
    ``FOR UPDATE SKIP LOCKED``).
    """
    current_time = as_utc(now)
    stmt = (
        select(OutboxEvent)
        .where(_eligibility_clause(current_time, event_types=event_types))
        .order_by(OutboxEvent.available_at.asc(), OutboxEvent.id.asc())
        .limit(1)
    )
    if for_update_skip_locked:
        stmt = stmt.with_for_update(skip_locked=True)
    return stmt


def claim_next_event(
    db: Session,
    *,
    worker_id: str,
    lease_seconds: int | None = None,
    now: datetime | None = None,
    event_types: Sequence[str] | None = None,
) -> OutboxEvent | None:
    """
    Atomically claim one due pending event or expired processing lease.

    Sets ``status='processing'``, ``locked_at``, ``locked_by``,
    ``lease_expires_at``, increments ``attempts``, and commits the short claim
    transaction so no transaction is held open while processing media.
    """
    if event_types is not None and len(event_types) == 0:
        return None

    current_time = as_utc(now)
    lease_duration = (
        settings.post_worker_lease_seconds if lease_seconds is None else lease_seconds
    )
    lease_expires_at = current_time + timedelta(seconds=lease_duration)
    dialect_name = db.get_bind().dialect.name

    if dialect_name == "postgresql":
        stmt = build_claim_query(
            now=current_time,
            event_types=event_types,
            for_update_skip_locked=True,
        )
        event = db.scalar(stmt)
        if event is None:
            db.rollback()
            return None

        event.status = "processing"
        event.locked_at = current_time
        event.locked_by = worker_id
        event.lease_expires_at = lease_expires_at
        event.attempts = event.attempts + 1
        db.commit()
        db.refresh(event)
        return event

    # SQLite (and non-PostgreSQL) serialized fallback with atomic conditional UPDATE.
    eligibility = _eligibility_clause(current_time, event_types=event_types)
    with _sqlite_claim_lock:
        for _ in range(5):
            candidate_id = db.scalar(
                select(OutboxEvent.id)
                .where(eligibility)
                .order_by(OutboxEvent.available_at.asc(), OutboxEvent.id.asc())
                .limit(1)
            )
            if candidate_id is None:
                db.rollback()
                return None

            res = db.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == candidate_id, eligibility)
                .values(
                    status="processing",
                    locked_at=current_time,
                    locked_by=worker_id,
                    lease_expires_at=lease_expires_at,
                    attempts=OutboxEvent.attempts + 1,
                )
            )
            if res.rowcount == 1:
                db.commit()
                event = db.get(OutboxEvent, candidate_id)
                if event is not None:
                    db.refresh(event)
                return event

            db.rollback()

    return None


def renew_event_lease(
    db: Session,
    *,
    event_id: int,
    worker_id: str,
    lease_seconds: int | None = None,
    now: datetime | None = None,
) -> bool:
    """
    Extend ``lease_expires_at`` only if ``locked_by`` still matches ``worker_id``.
    Commits immediately and returns True if the lease was renewed.
    """
    current_time = as_utc(now)
    lease_duration = (
        settings.post_worker_lease_seconds if lease_seconds is None else lease_seconds
    )
    new_expiry = current_time + timedelta(seconds=lease_duration)
    res = db.execute(
        update(OutboxEvent)
        .where(
            OutboxEvent.id == event_id,
            OutboxEvent.status == "processing",
            OutboxEvent.locked_by == worker_id,
        )
        .values(lease_expires_at=new_expiry)
    )
    if res.rowcount == 1:
        db.commit()
        return True
    db.rollback()
    return False


def _owner_filter(event_id: int, worker_id: str | None):
    clauses = [
        OutboxEvent.id == event_id,
        OutboxEvent.status == "processing",
    ]
    if worker_id is not None:
        clauses.append(OutboxEvent.locked_by == worker_id)
    return clauses


def mark_event_completed(
    db: Session,
    *,
    event_id: int,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """
    Stage ``processing -> completed`` in ``db`` without committing.

    Clears lease fields and any prior ``last_error``, and sets ``completed_at``.
    Returns True iff the row matched the expected ``processing`` state (and
    ``worker_id`` if given).
    """
    current_time = as_utc(now)
    res = db.execute(
        update(OutboxEvent)
        .where(*_owner_filter(event_id, worker_id))
        .values(
            status="completed",
            completed_at=current_time,
            last_error=None,
            locked_at=None,
            locked_by=None,
            lease_expires_at=None,
        )
    )
    return res.rowcount == 1


def mark_event_retry(
    db: Session,
    *,
    event_id: int,
    worker_id: str | None = None,
    error_message: str,
    available_at: datetime,
) -> bool:
    """
    Stage ``processing -> pending`` in ``db`` without committing.

    Clears lease fields, records sanitized ``last_error``, and sets the next
    ``available_at`` timestamp.
    """
    res = db.execute(
        update(OutboxEvent)
        .where(*_owner_filter(event_id, worker_id))
        .values(
            status="pending",
            available_at=as_utc(available_at),
            last_error=sanitize_error(error_message),
            locked_at=None,
            locked_by=None,
            lease_expires_at=None,
        )
    )
    return res.rowcount == 1


def mark_event_failed(
    db: Session,
    *,
    event_id: int,
    worker_id: str | None = None,
    error_message: str,
) -> bool:
    """
    Stage ``processing -> failed`` in ``db`` without committing.

    Clears lease fields and records sanitized ``last_error``.
    """
    res = db.execute(
        update(OutboxEvent)
        .where(*_owner_filter(event_id, worker_id))
        .values(
            status="failed",
            last_error=sanitize_error(error_message),
            locked_at=None,
            locked_by=None,
            lease_expires_at=None,
        )
    )
    return res.rowcount == 1
