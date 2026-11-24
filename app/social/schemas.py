"""
Pydantic schemas for the Phase 1 social API (Packet F).

Re-exports Packet B's frozen shared response models to avoid duplicate types.
Packet G will extend this module with engagement schemas as needed.
"""

from app.posts.schemas import (
    RelationshipState,
    UserSummary,
    UserSummaryPage,
)

__all__ = [
    "RelationshipState",
    "UserSummary",
    "UserSummaryPage",
]
