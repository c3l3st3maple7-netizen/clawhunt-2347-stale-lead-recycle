"""recycle_stale_leads — 5-day warning, 7-day recycle, idempotent per cycle.

Run hourly for Asia/Shanghai. Rules (see README):

* target: ``pool_status='owned'`` and stage in new/contacted/visit_scheduled/quoting
  (contracting and signed are never recycled)
* timer: ``max(last_follow_up_at, assigned_at)`` — only *valid* follow-ups move it
  (see :mod:`app.follow_up`)
* >= warn_days (5): one "2 天后将回收" notice per cycle to the owner
* >= recycle_days (7): owner_id=NULL, pool_status='public', recycle_count+1,
  ownership log action=recycle, notify owner + manager, stamp
  ``recycled_from_owner_id`` and ``reclaim_blocked_until`` (+15 days by default)
* settings come from the public-pool config (defaults 7 / 5 / 15)
* idempotent: row locks + ``sales_notify_log`` unique(lead_id, kind, cycle_key)
* committed in batches of 500 rows; notifications are sent only after the
  batch commit that persisted them, so a retry can never double-send.
"""
from __future__ import annotations

import datetime as dt
import logging
import uuid
import zoneinfo
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import Lead, NotifyLog, OwnershipLog, TeamMember
from app.pool_config import PoolConfig, load_pool_config

log = logging.getLogger(__name__)

SHANGHAI = zoneinfo.ZoneInfo("Asia/Shanghai")
RECYCLABLE_STAGES = frozenset({"new", "contacted", "visit_scheduled", "quoting"})
BATCH_SIZE = 500
#: Tolerance for app-server clock skew; a start time beyond this is bad data.
MAX_CLOCK_SKEW = dt.timedelta(minutes=5)

USER_AGENT = "recycle_stale_leads/1.0"

WARN_BODY = "2 天后将回收，请尽快跟进：{company}"
RECYCLE_BODY = "线索已回收至公海：{company}"
RECYCLE_MANAGER_BODY = "{owner} 的线索被回收：{company}"


class NotifyStub:
    """Stands in for the platform notification API; records what would be sent.

    Integration point: replace ``send`` with the platform notification client
    (POST /internal/notify) — the signature is (user_id, body).
    """

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, user_id: str, body: str) -> None:
        self.sent.append((user_id, body))


def _as_utc(value: dt.datetime | None, field: str = "now") -> dt.datetime:
    if value is None:
        return dt.datetime.now(dt.UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        # Assuming the server's local zone here would silently shift every
        # deadline by up to a day; refuse instead.
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(dt.UTC)


def _db_aware(value: dt.datetime) -> dt.datetime:
    """TIMESTAMPTZ columns come back aware; guard against naive drivers."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def timer_start(lead: Lead) -> dt.datetime | None:
    """The instant the recycle countdown started."""
    stamps = [
        _db_aware(stamp)
        for stamp in (lead.last_follow_up_at, lead.assigned_at)
        if stamp is not None
    ]
    return max(stamps) if stamps else None


def cycle_key(start: dt.datetime) -> str:
    """Stable key for one ownership cycle, expressed in Asia/Shanghai time.

    Minute precision is enough: a new cycle only begins when a valid follow-up
    moves the timer, which is at least a day away from the previous start.
    """
    return f"{start.astimezone(SHANGHAI):%Y%m%d%H%M}"


def _notify(
    session: Session,
    pending: list[tuple[str, str]],
    *,
    lead: Lead,
    kind: str,
    key: str,
    user_id: str,
    body: str,
    now: dt.datetime,
) -> bool:
    """Claim one notification slot atomically; False if this cycle already has it."""
    stmt = (
        pg_insert(NotifyLog)
        .values(
            org_id=lead.org_id,
            lead_id=lead.id,
            kind=kind,
            cycle_key=key,
            user_id=user_id,
            body=body,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["lead_id", "kind", "cycle_key"])
        .returning(NotifyLog.id)
    )
    if session.execute(stmt).scalar_one_or_none() is None:
        return False
    pending.append((user_id, body))
    return True


def _flush_notifications(
    notifier: NotifyStub, pending: list[tuple[str, str]], stats: dict[str, int]
) -> None:
    """Deliver already-committed notifications; a failure must not abort the job."""
    for user_id, body in pending:
        try:
            notifier.send(user_id, body)
        except Exception:  # noqa: BLE001 - one bad recipient must not stop the batch
            stats["notify_failed"] += 1
            log.exception("notification delivery failed user=%s body=%s", user_id, body)
        else:
            stats["notified"] += 1
    pending.clear()


def _manager_map(session: Session, org_id: uuid.UUID) -> dict[str, str]:
    rows = session.execute(
        select(TeamMember.owner_id, TeamMember.manager_id).where(TeamMember.org_id == org_id)
    ).all()
    return dict(rows)


def _batch_query(cursor: uuid.UUID | None, batch_size: int) -> Any:
    stmt = select(Lead).where(
        Lead.deleted_at.is_(None),
        Lead.pool_status == "owned",
        Lead.stage.in_(RECYCLABLE_STAGES),
    )
    if cursor is not None:
        stmt = stmt.where(Lead.id > cursor)
    # SKIP LOCKED: a second, overlapping run walks past rows this run is
    # already processing instead of recycling them twice.
    return stmt.order_by(Lead.id).limit(batch_size).with_for_update(skip_locked=True)


def recycle_stale_leads(
    session: Session,
    now: dt.datetime | None = None,
    *,
    batch_size: int = BATCH_SIZE,
    recycle_days: int | None = None,
    warn_days: int | None = None,
    reclaim_block_days: int | None = None,
    notifier: NotifyStub | None = None,
) -> dict[str, int]:
    """Process every stale owned lead once. Safe to call repeatedly."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    current = _as_utc(now)
    notifier = notifier or NotifyStub()
    pending: list[tuple[str, str]] = []
    stats = {
        "scanned": 0,
        "warned": 0,
        "recycled": 0,
        "batches": 0,
        "skipped": 0,
        "notified": 0,
        "notify_failed": 0,
    }
    configs: dict[uuid.UUID, PoolConfig] = {}
    managers: dict[uuid.UUID, dict[str, str]] = {}
    cursor: uuid.UUID | None = None

    while True:
        rows = list(session.scalars(_batch_query(cursor, batch_size)).all())
        if not rows:
            break
        cursor = rows[-1].id

        for lead in rows:
            stats["scanned"] += 1
            start = timer_start(lead)
            if start is None:  # excluded by the query, kept for safety
                log.warning("lead=%s has neither assigned_at nor last_follow_up_at", lead.id)
                stats["skipped"] += 1
                continue
            if start > current + MAX_CLOCK_SKEW:
                log.warning("lead=%s start=%s is in the future; skipped", lead.id, start.isoformat())
                stats["skipped"] += 1
                continue

            cfg = configs.get(lead.org_id)
            if cfg is None:
                cfg = load_pool_config(
                    session,
                    lead.org_id,
                    recycle_days=recycle_days,
                    warn_days=warn_days,
                    reclaim_block_days=reclaim_block_days,
                )
                configs[lead.org_id] = cfg
                log.info(
                    "org=%s pool config recycle_days=%s warn_days=%s reclaim_block_days=%s",
                    lead.org_id,
                    cfg.recycle_days,
                    cfg.warn_days,
                    cfg.reclaim_block_days,
                )

            elapsed = current - start
            key = cycle_key(start)

            if elapsed >= dt.timedelta(days=cfg.recycle_days):
                owner = lead.owner_id
                lead.recycled_from_owner_id = owner
                lead.reclaim_blocked_until = current + dt.timedelta(days=cfg.reclaim_block_days)
                lead.owner_id = None
                lead.pool_status = "public"
                lead.recycle_count = (lead.recycle_count or 0) + 1
                lead.updated_at = current
                session.add(
                    OwnershipLog(
                        org_id=lead.org_id,
                        lead_id=lead.id,
                        action="recycle",
                        from_owner=owner,
                        to_owner=None,
                        created_at=current,
                    )
                )
                if owner:
                    _notify(
                        session,
                        pending,
                        lead=lead,
                        kind="recycle",
                        key=key,
                        user_id=owner,
                        body=RECYCLE_BODY.format(company=lead.company_name),
                        now=current,
                    )
                    if lead.org_id not in managers:
                        managers[lead.org_id] = _manager_map(session, lead.org_id)
                    manager = managers[lead.org_id].get(owner)
                    if manager and manager != owner:
                        _notify(
                            session,
                            pending,
                            lead=lead,
                            kind="recycle_manager",
                            key=key,
                            user_id=manager,
                            body=RECYCLE_MANAGER_BODY.format(owner=owner, company=lead.company_name),
                            now=current,
                        )
                stats["recycled"] += 1
            elif elapsed >= dt.timedelta(days=cfg.warn_days):
                owner = lead.owner_id
                if owner and _notify(
                    session,
                    pending,
                    lead=lead,
                    kind="warn",
                    key=key,
                    user_id=owner,
                    body=WARN_BODY.format(company=lead.company_name),
                    now=current,
                ):
                    stats["warned"] += 1

        session.commit()
        _flush_notifications(notifier, pending, stats)
        stats["batches"] += 1

    return stats


#: Short alias used by tests and ad-hoc scripts.
run = recycle_stale_leads
