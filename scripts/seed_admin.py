from sqlalchemy import select
from pathlib import Path

from app.core.config import settings
from app.core.database import SessionLocal
from app.users.models import User
from app.users.security import hash_password

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def save_admin_id(user_id: int):
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    updated = False
    for index, line in enumerate(lines):
        if line.startswith("ADMIN_USER_ID="):
            lines[index] = f"ADMIN_USER_ID={user_id}"
            updated = True
            break
    if not updated:
        lines.append(f"ADMIN_USER_ID={user_id}")
    ENV_FILE.write_text("\n".join(lines) + "\n")


def main():
    if not settings.admin_email or not settings.admin_password:
        raise SystemExit("Set ADMIN_EMAIL and ADMIN_PASSWORD in .env first.")

    with SessionLocal() as db:
        user = db.scalar(
            select(User).where(
                (User.email == settings.admin_email)
                | (User.username == settings.admin_username)
            )
        )
        if user is None:
            user = User(
                email=settings.admin_email,
                username=settings.admin_username,
                hashed_password=hash_password(settings.admin_password),
            )
            db.add(user)
        else:
            user.email = settings.admin_email
            user.username = settings.admin_username
            user.hashed_password = hash_password(settings.admin_password)

        db.commit()
        db.refresh(user)
        save_admin_id(user.id)
        print(f"Admin test account ready: id={user.id} username={user.username}")


if __name__ == "__main__":
    main()
