"""
Pydantic schemas for the Phase 1 social API (Packets F & G).

Re-exports Packet B's frozen shared response models to avoid duplicate types.
"""

from app.posts.schemas import (
    CommentCreate,
    CommentPage,
    CommentRead,
    LikeState,
    PostPage,
    RelationshipState,
    SaveState,
    UserSummary,
    UserSummaryPage,
)

__all__ = [
    "CommentCreate",
    "CommentPage",
    "CommentRead",
    "LikeState",
    "PostPage",
    "RelationshipState",
    "SaveState",
    "UserSummary",
    "UserSummaryPage",
]
