"""
FastAPI routes for the Phase 1 social graph and engagement APIs (Packets F & G).

Routes:
  POST   /api/v1/users/{username}/follow
  DELETE /api/v1/users/{username}/follow
  GET    /api/v1/users/{username}/followers
  GET    /api/v1/users/{username}/following
  PUT    /api/v1/posts/{post_id}/like
  DELETE /api/v1/posts/{post_id}/like
  POST   /api/v1/posts/{post_id}/comments
  GET    /api/v1/posts/{post_id}/comments
  DELETE /api/v1/comments/{comment_id}
  PUT    /api/v1/posts/{post_id}/save
  DELETE /api/v1/posts/{post_id}/save
  GET    /api/v1/me/saved
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.social import engagement_service, follow_service
from app.social.schemas import (
    CommentCreate,
    CommentPage,
    CommentRead,
    LikeState,
    PostPage,
    RelationshipState,
    SaveState,
    UserSummaryPage,
)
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


@router.put("/posts/{post_id}/like", response_model=LikeState)
def like_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.like_post(db, post_id=post_id, current_user=current_user)


@router.delete("/posts/{post_id}/like", response_model=LikeState)
def unlike_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.unlike_post(db, post_id=post_id, current_user=current_user)


@router.post(
    "/posts/{post_id}/comments",
    response_model=CommentRead,
    status_code=status.HTTP_201_CREATED,
)
def create_comment(
    post_id: int,
    payload: CommentCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.create_comment(
        db,
        post_id=post_id,
        current_user=current_user,
        raw_body=payload.body,
    )


@router.get("/posts/{post_id}/comments", response_model=CommentPage)
def list_comments(
    post_id: int,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.list_comments(
        db,
        post_id=post_id,
        viewer_id=current_user.id,
        cursor=cursor,
        limit=limit,
    )


@router.delete("/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_comment(
    comment_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    engagement_service.delete_comment(
        db,
        comment_id=comment_id,
        current_user_id=current_user.id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/posts/{post_id}/save", response_model=SaveState)
def save_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.save_post(db, post_id=post_id, current_user=current_user)


@router.delete("/posts/{post_id}/save", response_model=SaveState)
def unsave_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.unsave_post(db, post_id=post_id, current_user=current_user)


@router.get("/me/saved", response_model=PostPage)
def list_saved_posts(
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return engagement_service.list_saved_posts(
        db,
        current_user_id=current_user.id,
        cursor=cursor,
        limit=limit,
    )
