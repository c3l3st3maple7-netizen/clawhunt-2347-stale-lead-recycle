"""Reproducible demo: seed fictional leads, run the job twice, print the log.

Used to produce docs/run-log-sample.txt. Destructive: it truncates the five
demo tables in DATABASE_URL, so never point it at a real database.
"""
from __future__ import annotations

import datetime as dt
import logging
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_engine
from app.models import Lead, TeamMember
from app.service import NotifyStub, run

NOW = dt.datetime(2026, 12, 6, 3, 0, tzinfo=dt.UTC)  # 11:00 Asia/Shanghai
ORG = uuid.UUID(int=1)
ORG2 = uuid.UUID(int=9)
SITE = uuid.UUID(int=2)


def _lead(name: str, *, stage: str = "new", owner: str = "kim", assigned: float,
          followed: float | None = None, org: uuid.UUID = ORG) -> Lead:
    return Lead(
        org_id=org,
        site_id=SITE,
        company_name=name,
        stage=stage,
        owner_id=owner,
        pool_status="owned",
        assigned_at=NOW - dt.timedelta(days=assigned),
        last_follow_up_at=None if followed is None else NOW - dt.timedelta(days=followed),
    )


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)-5s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE sales_notify_log, sales_ownership_log, sales_lead, "
                "sales_team_member, sales_pool_config RESTART IDENTITY CASCADE"
            )
        )
    with Session(engine) as session:
        session.execute(text("SET TIME ZONE 'Asia/Shanghai'"))  # deterministic display of timestamptz
        session.add_all(
            [
                TeamMember(org_id=ORG, owner_id="kim", manager_id="lee"),
                TeamMember(org_id=ORG2, owner_id="han", manager_id="park"),
            ]
        )
        session.add_all(
            [
                _lead("A-会员企业（5.1 天未跟进）", assigned=5.1),
                _lead("B-会员企业（7.05 天未跟进）", assigned=7.05),
                _lead("C-会员企业（contracting 30 天）", stage="contracting", assigned=30),
                _lead("D-会员企业（重新跟进 1 天前）", assigned=20, followed=1),
            ]
        )
        session.commit()

        notifier = NotifyStub()
        print("seeded 4 fictional leads: 5.1d stale, 7.05d stale, contracting (never recycled),")
        print("and one re-followed 1 day ago; eligible targets for this job = 3")
        print(f"\n=== run #1 (hourly cron tick, 11:00 Asia/Shanghai)  now={NOW.isoformat()} ===")
        first = run(session, NOW, notifier=notifier)
        print(f"stats={first}")
        next_tick = NOW + dt.timedelta(hours=1)
        print(f"\n=== run #2 (next hourly cron tick, 12:00 Asia/Shanghai)  now={next_tick.isoformat()} ===")
        second = run(session, next_tick, notifier=notifier)
        print(f"stats={second}")

        print("\n=== notifications delivered (run #1 + #2, no duplicates) ===")
        for user, body in notifier.sent:
            print(f"  -> {user}: {body}")

        print("\n=== lead state after two runs ===")
        rows = session.execute(
            text(
                "SELECT company_name, stage, coalesce(owner_id, '-') AS owner, pool_status, "
                "recycle_count, coalesce(reclaim_blocked_until::text, '-') AS blocked_until "
                "FROM sales_lead ORDER BY company_name"
            )
        ).all()
        for row in rows:
            print("  " + " | ".join(str(value) for value in row))

        print("\n=== ownership log ===")
        for row in session.execute(
            text("SELECT action, from_owner, to_owner, created_at FROM sales_ownership_log")
        ).all():
            print(f"  {row[0]} from={row[1]} to={row[2] or '-'} at={row[3].isoformat()}")

    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE sales_notify_log, sales_ownership_log, sales_lead, "
                "sales_team_member, sales_pool_config RESTART IDENTITY CASCADE"
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
