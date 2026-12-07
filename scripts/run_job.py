"""Hourly entry point: python -m scripts.run_job (cron: 5 * * * *, TZ=Asia/Shanghai).

Schema is owned by Alembic; the job never issues DDL. Exit code 0 means every
batch committed; any exception is logged and returns 1 so cron/alerting fires.
"""
from __future__ import annotations

import logging
import sys
import time

from sqlalchemy.orm import Session

from app.db import get_engine
from app.service import recycle_stale_leads

log = logging.getLogger("recycle_stale_leads")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    started = time.monotonic()
    log.info("recycle_stale_leads start")
    with Session(get_engine()) as session:
        stats = recycle_stale_leads(session)
    log.info(
        "recycle_stale_leads done scanned=%d warned=%d recycled=%d skipped=%d "
        "batches=%d notified=%d notify_failed=%d elapsed_ms=%d",
        stats["scanned"],
        stats["warned"],
        stats["recycled"],
        stats["skipped"],
        stats["batches"],
        stats["notified"],
        stats["notify_failed"],
        int((time.monotonic() - started) * 1000),
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - cron needs a non-zero status
        log.exception("recycle_stale_leads failed")
        sys.exit(1)
