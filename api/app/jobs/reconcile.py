"""Reconciler: one process (Postgres advisory lock), loops every few seconds.

- expires holds that ran out and unresolved payments past the hard limit
- queries M-Pesa for attempts that got no callback, or whose success needs confirming
- applies callbacks that arrived before their STK response was saved
- sends (in development: logs) queued emails

    python -m app.jobs.reconcile          # loop
    python -m app.jobs.reconcile --once   # one pass
"""

import logging
import sys
import time

from sqlalchemy import text

from app.admin.service import wipe_personal_data
from app.booking.claims import expire_stale_orders
from app.config import settings
from app.db import engine
from app.payments import service

log = logging.getLogger("reconcile")
LOCK_KEY = 7_231_001
INTERVAL_S = 3
WIPE_EVERY_S = 600  # personal-data wipe: every 10 minutes is plenty for a 30-day rule
_last_wipe = 0.0


def run_once(force_wipe: bool = False) -> dict:
    global _last_wipe
    with engine.begin() as conn:
        expired = expire_stale_orders(conn)
    wiped = 0
    if force_wipe or time.monotonic() - _last_wipe >= WIPE_EVERY_S:
        wiped = wipe_personal_data()
        _last_wipe = time.monotonic()
    return {
        "wiped": wiped,
        "expired": expired,
        "queried": service.reconcile_due(),
        "early_callbacks": service.apply_unmatched_callbacks(),
        "emails": service.send_outbox(),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings.check()
    with engine.connect() as lock_conn:
        if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar_one():
            log.error("another reconciler is running; exiting")
            sys.exit(1)
        log.info("reconciler started (provider=%s)", settings.payment_provider)
        once = "--once" in sys.argv
        while True:
            try:
                stats = run_once()
                if any(stats.values()):
                    log.info("pass: %s", stats)
            except Exception:  # noqa: BLE001 - keep looping; each pass is independent
                log.exception("reconcile pass failed")
            if once:
                break
            time.sleep(INTERVAL_S)


if __name__ == "__main__":
    main()
