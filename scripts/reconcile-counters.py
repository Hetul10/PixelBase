"""
Standalone CLI command for counter reconciliation (Packet I).

Usage:
    python scripts/reconcile-counters.py           # dry-run: report drift only
    python scripts/reconcile-counters.py --apply   # repair drifted counters

Verifies database connectivity via ``check_database_connection()`` and disposes
the SQLAlchemy engine on exit.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.activity import models as _activity_models  # noqa: E402, F401
from app.core.database import SessionLocal, check_database_connection, engine  # noqa: E402
from app.posts import models as _post_models  # noqa: E402, F401
from app.posts.reconcile import reconcile_counters  # noqa: E402
from app.social import models as _social_models  # noqa: E402, F401
from app.users import models as _user_models  # noqa: E402, F401


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reconcile materialized UserStats and PostStats counters."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply counter repairs to the database (default is dry-run report only).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    args = _parse_args(argv)

    try:
        check_database_connection()
    except RuntimeError as exc:
        logging.getLogger("pixelbase.reconcile").critical(
            "Reconciliation aborted: %s", exc
        )
        return 1

    try:
        with SessionLocal() as db:
            report = reconcile_counters(db, apply=args.apply)
    finally:
        engine.dispose()

    for diff in report.user_diffs + report.post_diffs:
        print(
            f"DRIFT {diff.entity_type} id={diff.entity_id} "
            f"field={diff.field} stored={diff.stored} expected={diff.expected}"
        )

    if not report.has_drift:
        print("No counter drift detected.")
        return 0

    if args.apply:
        print(
            f"Applied repairs: users_repaired={report.users_repaired} "
            f"posts_repaired={report.posts_repaired}"
        )
    else:
        print(
            f"Dry-run complete: {len(report.user_diffs)} user counter diff(s), "
            f"{len(report.post_diffs)} post counter diff(s). Pass --apply to repair."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
