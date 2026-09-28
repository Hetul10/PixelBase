from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.users.models import User
from app.users.router import get_current_user
from app.users.schemas import ProfileUpdate, UserRead


router = APIRouter(prefix="/api/v1/profile", tags=["profile"])
UPLOAD_DIR = Path(__file__).resolve().parents[2] / "uploads" / "avatars"
ALLOWED_AVATAR_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
MAX_AVATAR_BYTES = 5 * 1024 * 1024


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


@router.post("/avatar", response_model=UserRead)
def upload_avatar(
    file: UploadFile,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    extension = ALLOWED_AVATAR_TYPES.get(file.content_type or "")
    if not extension:
        raise HTTPException(status_code=415, detail="Avatar must be a JPG, PNG, WEBP, or GIF image")

    contents = file.file.read()
    if len(contents) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="Avatar must be 5 MB or smaller")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}{extension}"
    destination = UPLOAD_DIR / filename
    destination.write_bytes(contents)
    previous_url = current_user.avatar_url
    current_user.avatar_url = f"/uploads/avatars/{filename}"
    db.commit()
    db.refresh(current_user)

    if previous_url and previous_url.startswith("/uploads/avatars/"):
        previous_file = UPLOAD_DIR / Path(previous_url).name
        if previous_file != destination and previous_file.exists():
            previous_file.unlink()
    return current_user


@router.get("/avatar/{filename}")
def read_avatar(filename: str):
    avatar = UPLOAD_DIR / Path(filename).name
    if not avatar.is_file():
        raise HTTPException(status_code=404, detail="Avatar not found")
    return FileResponse(avatar)
