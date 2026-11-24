"""
ORM model for the transactional outbox: durable job/event delivery.

OutboxEvent has no FK on aggregate_id because it is polymorphic (it may
reference posts, media, users, or future aggregates).  Do not add one.

All timestamps are UTC-aware.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# ---------------------------------------------------------------------------
# OutboxEvent
# ---------------------------------------------------------------------------

OUTBOX_STATUS_VALUES = ("pending", "processing", "completed", "failed")


class OutboxEvent(Base):
    """
    Durable hand-off record for image processing, cleanup, and future
    notifications.

    Worker claim cycle:
      pending  -> processing  (claim: set locked_at / locked_by / lease_expires_at / attempts++)
      processing -> completed (success: clear lease, set completed_at)
      processing -> pending   (retryable failure: clear lease, set available_at with backoff)
      processing -> failed    (terminal: clear lease, keep last_error)

    An expired processing lease (lease_expires_at <= now()) is reclaimable.
    """

    __tablename__ = "outbox_events"

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_outbox_events_status",
        ),
        # Worker claim: select due pending events.
        Index("ix_outbox_status_available_id", "status", "available_at", "id"),
        # Expired-lease recovery: reclaim stale processing events.
        Index("ix_outbox_status_lease_id", "status", "lease_expires_at", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # What happened and to what aggregate.
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(100), nullable=False)
    # Polymorphic reference — no DB foreign key; the type determines the table.
    aggregate_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Arbitrary JSON payload stored by the enqueuing service.
    payload_json: Mapped[dict | None] = mapped_column(
        sa.JSON().with_variant(JSON(), "postgresql"),
        nullable=True,
    )

    # Lifecycle fields.
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # When the event becomes eligible for a worker claim.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Lease fields — all nullable until a worker claims the event.
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Error tracking — sanitized; must never contain credentials or media bytes.
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
