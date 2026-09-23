from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.logging_config import get_logger
from app.users.models import RefreshToken, RevokedAccessToken, User
from app.users.schemas import RefreshRequest, Token, UserCreate, UserRead
from app.users.security import create_access_token, create_refresh_token, hash_password, hash_token, verify_password


router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = get_logger("pixelbase.auth")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register(payload: UserCreate, db: Session = Depends(get_db)):
    existing = db.scalar(select(User).where(or_(User.email == payload.email, User.username == payload.username)))
    if existing:
        logger.warning("Registration rejected for existing email or username")
        raise HTTPException(status_code=409, detail="Email or username already exists")

    user = User(email=payload.email, username=payload.username, hashed_password=hash_password(payload.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    logger.info("User registered username=%s", user.username)
    return user


@router.post("/login", response_model=Token)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.scalar(
        select(User).where(
            or_(User.email == form_data.username, User.username == form_data.username)
        )
    )
    if not user or not verify_password(form_data.password, user.hashed_password):
        logger.warning("Login failed identifier=%s", form_data.username)
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    logger.info("Login succeeded username=%s", user.username)
    return issue_tokens(user, db)


def issue_tokens(user: User, db: Session) -> Token:
    access_token, _, _ = create_access_token(str(user.id))
    refresh_token, refresh_hash, refresh_expires = create_refresh_token()
    db.add(RefreshToken(user_id=user.id, token_hash=refresh_hash, expires_at=refresh_expires))
    db.commit()
    return Token(access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=Token)
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)):
    token_record = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(payload.refresh_token)))
    now = datetime.now(UTC)
    expires_at = token_record.expires_at.replace(tzinfo=UTC) if token_record and token_record.expires_at.tzinfo is None else (token_record.expires_at if token_record else None)
    if not token_record or token_record.revoked_at or expires_at <= now:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    user = db.get(User, token_record.user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    token_record.revoked_at = now
    result = issue_tokens(user, db)
    return result


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    payload: RefreshRequest,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    now = datetime.now(UTC)
    refresh_record = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(payload.refresh_token)))
    if refresh_record and not refresh_record.revoked_at:
        refresh_record.revoked_at = now

    try:
        access_payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        jti = access_payload.get("jti")
        expires = access_payload.get("exp")
        if jti and expires:
            already_revoked = db.scalar(select(RevokedAccessToken).where(RevokedAccessToken.jti == jti))
            if not already_revoked:
                db.add(RevokedAccessToken(jti=jti, expires_at=datetime.fromtimestamp(expires, UTC)))
    except (JWTError, TypeError, ValueError):
        pass

    db.commit()


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    credentials_error = HTTPException(status_code=401, detail="Could not validate credentials")
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user_id = payload.get("sub")
        jti = payload.get("jti")
        if not user_id or payload.get("type") != "access" or not jti:
            raise credentials_error
    except JWTError as exc:
        raise credentials_error from exc

    if db.scalar(select(RevokedAccessToken).where(RevokedAccessToken.jti == jti)):
        raise credentials_error

    try:
        user = db.get(User, int(user_id))
    except (TypeError, ValueError):
        raise credentials_error
    if not user:
        raise credentials_error
    return user


@router.get("/me", response_model=UserRead)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user
