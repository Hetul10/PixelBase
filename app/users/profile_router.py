from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.users.models import User
from app.users.router import get_current_user
from app.users.schemas import ProfileUpdate, UserRead


router = APIRouter(prefix="/api/v1/profile", tags=["profile"])


@router.get("", response_model=UserRead)
def read_profile(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("", response_model=UserRead)
def update_profile(
    payload: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.username is not None and payload.username != current_user.username:
        existing = db.scalar(select(User).where(User.username == payload.username, User.id != current_user.id))
        if existing:
            raise HTTPException(status_code=409, detail="Username already exists")
        current_user.username = payload.username
    if "bio" in payload.model_fields_set:
        current_user.bio = payload.bio

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Username already exists") from exc
    db.refresh(current_user)
    return current_user
