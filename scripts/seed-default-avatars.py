"""Upload the built-in default avatars to the configured object store."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.storage import seed_default_avatars  # noqa: E402


if __name__ == "__main__":
    try:
        seed_default_avatars()
    except Exception as exc:
        raise SystemExit(f"Could not seed default avatars. Is MinIO running at the configured endpoint?\n{exc}") from exc
    print("Default avatars seeded into MinIO.")
