"""
Standalone CLI entrypoint for the PixelBase outbox worker (Packet D).

Usage:
    python scripts/run-worker.py --once
    python scripts/run-worker.py --poll-interval 1.0

Has no FastAPI server dependency. Runs ``check_database_connection()`` before
polling and disposes the SQLAlchemy engine on exit.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Import all ORM model modules so SQLAlchemy metadata is complete without app.main.
from app.activity import models as _activity_models  # noqa: E402, F401
from app.activity.worker import run_worker  # noqa: E402
from app.core.database import engine  # noqa: E402
from app.posts import models as _post_models  # noqa: E402, F401
from app.social import models as _social_models  # noqa: E402, F401
from app.users import models as _user_models  # noqa: E402, F401


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the PixelBase outbox worker.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Claim and process at most one due outbox event, then exit.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=1.0,
        help="Polling interval in seconds when the queue is empty (default: 1.0).",
    )
    parser.add_argument(
        "--worker-id",
        type=str,
        default=None,
        help="Optional explicit worker identifier.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    args = _parse_args(argv)
    stop_event = threading.Event()

    def _handle_signal(_signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        run_worker(
            once=args.once,
            poll_interval_seconds=args.poll_interval,
            worker_id=args.worker_id,
            stop_event=stop_event,
        )
    except RuntimeError as exc:
        logging.getLogger("pixelbase.worker").critical("Worker startup aborted: %s", exc)
        return 1
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        engine.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
