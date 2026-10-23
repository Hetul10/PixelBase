from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.storage import copy_object, delete_object, read_object, seed_default_avatars, upload_object
from app.users.models import User
from app.users.router import get_current_user
from app.users.schemas import ProfileUpdate, UserRead


router = APIRouter(prefix="/api/v1/profile", tags=["profile"])
ALLOWED_AVATAR_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
MAX_AVATAR_BYTES = 5 * 1024 * 1024
DEFAULT_AVATAR_NAMES = {"cat", "fox", "bear", "dog"}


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

    object_key = f"avatars/{uuid4().hex}{extension}"
    try:
        upload_object(object_key, contents, file.content_type)
    except (BotoCoreError, ClientError) as exc:
        raise HTTPException(status_code=503, detail="Avatar storage is unavailable") from exc
    previous_url = current_user.avatar_url
    current_user.avatar_url = f"/api/v1/profile/avatar/{object_key}"
    db.commit()
    db.refresh(current_user)

    if previous_url and previous_url.startswith("/api/v1/profile/avatar/avatars/"):
        try:
            delete_object(previous_url.rsplit("/avatar/", 1)[1])
        except (BotoCoreError, ClientError):
            pass
    return current_user


@router.get("/avatar/{object_key:path}")
def read_avatar(object_key: str):
    try:
        stored = read_object(object_key)
    except (BotoCoreError, ClientError) as exc:
        if object_key.startswith("defaults/"):
            try:
                seed_default_avatars()
                stored = read_object(object_key)
            except Exception:
                raise HTTPException(status_code=404, detail="Avatar not found") from exc
        else:
            raise HTTPException(status_code=404, detail="Avatar not found") from exc
    return StreamingResponse(stored["Body"], media_type=stored.get("ContentType", "application/octet-stream"))


@router.post("/avatar/default/{name}", response_model=UserRead)
def choose_default_avatar(
    name: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if name not in DEFAULT_AVATAR_NAMES:
        raise HTTPException(status_code=404, detail="Default avatar not found")
    object_key = f"avatars/{uuid4().hex}.svg"
    try:
        copy_object(f"defaults/{name}.svg", object_key)
    except (BotoCoreError, ClientError):
        try:
            seed_default_avatars()
            copy_object(f"defaults/{name}.svg", object_key)
        except (BotoCoreError, ClientError) as exc:
            raise HTTPException(status_code=503, detail="Avatar storage is unavailable") from exc
    previous_url = current_user.avatar_url
    current_user.avatar_url = f"/api/v1/profile/avatar/{object_key}"
    db.commit()
    db.refresh(current_user)
    if previous_url and previous_url.startswith("/api/v1/profile/avatar/avatars/"):
        try:
            delete_object(previous_url.rsplit("/avatar/", 1)[1])
        except (BotoCoreError, ClientError):
            pass
    return current_user
