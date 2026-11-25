"""
FastAPI routes for the Phase 1 Post lifecycle API (Packet E).

Routes:
  POST   /api/v1/posts
  GET    /api/v1/posts/{post_id}
  GET    /api/v1/users/{username}/posts
  DELETE /api/v1/posts/{post_id}
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Header, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rate_limit import execute_logged_action, require_rate_limit
from app.posts import service as post_service
from app.posts.schemas import PostPage, PostRead
from app.users.models import User
from app.users.router import get_current_user

router = APIRouter(prefix="/api/v1", tags=["posts"])


@router.post(
    "/posts",
    response_model=PostRead,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_post(
    request: Request,
    response: Response,
    file: UploadFile,
    caption: str | None = Form(default=None),
    location_name: str | None = Form(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _rate_limit: None = Depends(require_rate_limit("post.create")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    status_code, body = execute_logged_action(
        action="post.create",
        request=request,
        actor_id=current_user.id,
        target=lambda res: f"post:{res[1].get('id')}",
        fn=lambda: post_service.create_post(
            db,
            current_user=current_user,
            idempotency_key_header=idempotency_key,
            upload=file,
            caption=caption,
            location_name=location_name,
        ),
    )
    response.status_code = status_code
    return PostRead.model_validate(body)


@router.get("/posts/{post_id}", response_model=PostRead)
def get_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return post_service.get_post(db, post_id=post_id, viewer_id=current_user.id)


@router.get("/users/{username}/posts", response_model=PostPage)
def list_user_posts(
    username: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return post_service.list_user_posts(
        db,
        username=username,
        viewer_id=current_user.id,
        cursor=cursor,
        limit=limit,
    )


@router.delete("/posts/{post_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_post(
    post_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    execute_logged_action(
        action="post.delete",
        request=request,
        actor_id=current_user.id,
        target=f"post:{post_id}",
        fn=lambda: post_service.delete_post(db, post_id=post_id, current_user_id=current_user.id),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
