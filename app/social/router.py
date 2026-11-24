"""
FastAPI routes for the Phase 1 social graph API (Packet F).

Routes:
  POST   /api/v1/users/{username}/follow
  DELETE /api/v1/users/{username}/follow
  GET    /api/v1/users/{username}/followers
  GET    /api/v1/users/{username}/following
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.social import follow_service
from app.social.schemas import RelationshipState, UserSummaryPage
from app.users.models import User
from app.users.router import get_current_user

router = APIRouter(prefix="/api/v1", tags=["social"])


@router.post("/users/{username}/follow", response_model=RelationshipState)
def follow_user(
    username: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return follow_service.follow_user(db, current_user=current_user, username=username)


@router.delete("/users/{username}/follow", status_code=status.HTTP_204_NO_CONTENT)
def unfollow_user(
    username: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    follow_service.unfollow_user(db, current_user=current_user, username=username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/users/{username}/followers", response_model=UserSummaryPage)
def list_followers(
    username: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return follow_service.list_followers(
        db,
        username=username,
        viewer_id=current_user.id,
        cursor=cursor,
        limit=limit,
    )


@router.get("/users/{username}/following", response_model=UserSummaryPage)
def list_following(
    username: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return follow_service.list_following(
        db,
        username=username,
        viewer_id=current_user.id,
        cursor=cursor,
        limit=limit,
    )
