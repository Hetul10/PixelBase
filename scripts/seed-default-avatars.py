"""Upload the built-in default avatars to the configured object store."""

from app.core.storage import seed_default_avatars


if __name__ == "__main__":
    seed_default_avatars()
    print("Default avatars seeded into MinIO.")
