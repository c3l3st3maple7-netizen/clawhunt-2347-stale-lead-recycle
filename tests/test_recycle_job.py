"""Acceptance criteria of S3-SALES-008 on frozen time."""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Lead, NotifyLog, OwnershipLog, PoolConfigRow, TeamMember
from app.service import RECYCLABLE_STAGES, NotifyStub, cycle_key, run, timer_start
from tests.conftest import NOW, ORG, ORG2, make_lead


def get(session: Session, lead_id: uuid.UUID) -> Lead:
    session.expire_all()
    row = session.get(Lead, lead_id)
    assert row is not None
    return row


def count(session: Session, model: type) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def notified(notifier: NotifyStub) -> set[str]:
    return {user for user, _ in notifier.sent}


# ---------------------------------------------------------------- criteria 1+2

def test_day5_sends_one_warning_and_second_run_does_not_repeat(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=5.1)
    notifier = NotifyStub()
    first = run(session, NOW, notifier=notifier)
    assert first["warned"] == 1
    assert first["recycled"] == 0
    assert notifier.sent == [("kim", "2 天后将回收，请尽快跟进：Fictional Lead")]
    assert get(session, lead.id).pool_status == "owned"

    second = run(session, NOW + dt.timedelta(hours=1), notifier=notifier)
    assert second["warned"] == 0
    assert len(notifier.sent) == 1
    assert count(session, NotifyLog) == 1


def test_exactly_five_days_warns(session: Session) -> None:
    make_lead(session, assigned_days_ago=5)
    assert run(session, NOW)["warned"] == 1


def test_one_second_before_five_days_does_not_warn(session: Session) -> None:
    make_lead(session, assigned_days_ago=5, followed_days_ago=None)
    lead = session.scalars(select(Lead)).one()
    lead.assigned_at = NOW - dt.timedelta(days=5) + dt.timedelta(seconds=1)
    session.commit()
    stats = run(session, NOW)
    assert stats["warned"] == 0
    assert get(session, lead.id).pool_status == "owned"


def test_day7_recycles_with_bookkeeping_notifications_and_log(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=7.05)
    notifier = NotifyStub()
    stats = run(session, NOW, notifier=notifier)
    assert stats["recycled"] == 1
    assert stats["warned"] == 0  # recycle wins over the warning at >= 7 days
    row = get(session, lead.id)
    assert row.owner_id is None
    assert row.pool_status == "public"
    assert row.recycle_count == 1
    assert row.recycled_from_owner_id == "kim"
    assert row.reclaim_blocked_until == NOW + dt.timedelta(days=15)
    # criterion 4, to the microsecond: recycle time + 15 days (no DB now())
    assert row.reclaim_blocked_until - NOW == dt.timedelta(days=15)

    log = session.scalars(select(OwnershipLog).where(OwnershipLog.lead_id == lead.id)).one()
    assert log.action == "recycle"
    assert log.from_owner == "kim"
    assert log.to_owner is None
    assert log.org_id == ORG
    assert log.created_at == NOW
    assert notified(notifier) == {"kim", "lee"}
    assert len(notifier.sent) == 2


def test_exactly_seven_days_recycles(session: Session) -> None:
    make_lead(session, assigned_days_ago=7)
    assert run(session, NOW)["recycled"] == 1


def test_one_minute_before_seven_days_only_warns(session: Session) -> None:
    make_lead(session, assigned_days_ago=7)
    lead = session.scalars(select(Lead)).one()
    lead.assigned_at = NOW - dt.timedelta(days=7) + dt.timedelta(minutes=1)
    session.commit()
    stats = run(session, NOW)
    assert stats["recycled"] == 0
    assert stats["warned"] == 1
    assert get(session, lead.id).pool_status == "owned"


def test_contracting_and_signed_are_never_recycled(session: Session) -> None:
    contracting = make_lead(session, name="Contracting", stage="contracting", assigned_days_ago=30)
    signed = make_lead(session, name="Signed", stage="signed", assigned_days_ago=40)
    notifier = NotifyStub()
    stats = run(session, NOW, notifier=notifier)
    assert stats["recycled"] == 0
    assert stats["warned"] == 0
    assert stats["scanned"] == 0
    assert get(session, contracting.id).pool_status == "owned"
    assert get(session, signed.id).pool_status == "owned"
    assert notifier.sent == []
    assert count(session, OwnershipLog) == 0


def test_all_four_recyclable_stages_are_targeted(session: Session) -> None:
    for stage in sorted(RECYCLABLE_STAGES):
        make_lead(session, name=f"Lead {stage}", stage=stage, assigned_days_ago=8)
    assert run(session, NOW)["recycled"] == 4


def test_unknown_stage_is_not_recycled(session: Session) -> None:
    lead = make_lead(session, stage="lost", assigned_days_ago=30)
    assert run(session, NOW)["scanned"] == 0
    assert get(session, lead.id).pool_status == "owned"


def test_timer_starts_at_last_follow_up_not_assignment(session: Session) -> None:
    fresh = make_lead(session, name="Fresh", assigned_days_ago=20, followed_days_ago=1)
    stale = make_lead(session, name="Stale", assigned_days_ago=8)
    stats = run(session, NOW)
    assert stats["recycled"] == 1
    assert get(session, fresh.id).pool_status == "owned"
    assert get(session, stale.id).pool_status == "public"


def test_follow_up_older_than_assignment_does_not_extend_the_timer(session: Session) -> None:
    """Imported history can be older than the assignment; max() must ignore it."""
    lead = make_lead(session, assigned_days_ago=8, followed_days_ago=9)
    assert run(session, NOW)["recycled"] == 1
    assert get(session, lead.id).pool_status == "public"


def test_timer_start_is_max_of_both_stamps(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=9, followed_days_ago=8)
    assert timer_start(lead) == NOW - dt.timedelta(days=8)


# ------------------------------------------------------------------ criterion 3

def test_two_runs_are_idempotent(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=8)
    first = run(session, NOW)
    second = run(session, NOW + dt.timedelta(minutes=15))
    assert first["recycled"] == 1
    assert second["recycled"] == 0
    assert second["warned"] == 0
    assert get(session, lead.id).recycle_count == 1
    assert count(session, OwnershipLog) == 1
    assert count(session, NotifyLog) == 2


def test_warning_then_recycle_never_duplicates_notifications(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=6)
    notifier = NotifyStub()
    assert run(session, NOW, notifier=notifier)["warned"] == 1
    assert run(session, NOW, notifier=notifier)["warned"] == 0
    stats = run(session, NOW + dt.timedelta(days=1), notifier=notifier)
    assert stats["recycled"] == 1
    bodies = [body for _, body in notifier.sent]
    assert bodies.count("2 天后将回收，请尽快跟进：Fictional Lead") == 1
    assert get(session, lead.id).recycle_count == 1


def test_concurrent_run_skips_rows_locked_by_another_run(session: Session, engine) -> None:
    lead = make_lead(session, assigned_days_ago=8)
    from sqlalchemy.orm import Session as OrmSession

    with OrmSession(engine) as other, other.begin():
        other.execute(select(Lead).where(Lead.id == lead.id).with_for_update())
        stats = run(session, NOW)
        assert stats["scanned"] == 0
        assert stats["recycled"] == 0
    # After the lock is released the row is processed exactly once.
    assert run(session, NOW)["recycled"] == 1
    assert get(session, lead.id).recycle_count == 1


def test_reclaim_block_survives_later_runs(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=8)
    run(session, NOW)
    until = get(session, lead.id).reclaim_blocked_until
    assert until == NOW + dt.timedelta(days=15)
    run(session, NOW + dt.timedelta(days=1))
    assert get(session, lead.id).reclaim_blocked_until == until


def test_recycled_lead_is_not_picked_up_again(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=30)
    run(session, NOW)
    stats = run(session, NOW + dt.timedelta(days=1))
    assert stats["scanned"] == 0
    assert get(session, lead.id).recycle_count == 1


def test_soft_deleted_lead_is_ignored(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=30, deleted=True)
    assert run(session, NOW)["scanned"] == 0
    assert get(session, lead.id).pool_status == "owned"
    assert count(session, NotifyLog) == 0


def test_lead_already_in_public_pool_is_ignored(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=30, owner=None, pool="public")
    assert run(session, NOW)["scanned"] == 0
    assert get(session, lead.id).pool_status == "public"


# ---------------------------------------------------------------- notifications

def test_owner_without_manager_gets_only_the_owner_notice(session: Session) -> None:
    make_lead(session, owner="solo", assigned_days_ago=8)
    notifier = NotifyStub()
    run(session, NOW, notifier=notifier)
    assert notifier.sent == [("solo", "线索已回收至公海：Fictional Lead")]


def test_manager_equal_to_owner_is_not_notified_twice(session: Session) -> None:
    session.add(TeamMember(org_id=ORG, owner_id="self", manager_id="self"))
    session.commit()
    make_lead(session, owner="self", assigned_days_ago=8)
    notifier = NotifyStub()
    run(session, NOW, notifier=notifier)
    assert len(notifier.sent) == 1


def test_owned_lead_without_owner_is_recycled_without_notification(session: Session) -> None:
    lead = make_lead(session, owner=None, assigned_days_ago=8)
    notifier = NotifyStub()
    stats = run(session, NOW, notifier=notifier)
    assert stats["recycled"] == 1
    assert notifier.sent == []
    row = get(session, lead.id)
    assert row.pool_status == "public"
    assert row.recycled_from_owner_id is None


def test_notification_failure_does_not_roll_back_the_recycle(session: Session) -> None:
    class FailingNotifier(NotifyStub):
        def send(self, user_id: str, body: str) -> None:
            raise RuntimeError("notification gateway down")

    lead = make_lead(session, assigned_days_ago=8)
    stats = run(session, NOW, notifier=FailingNotifier())
    assert stats["recycled"] == 1
    assert stats["notify_failed"] == 2
    assert get(session, lead.id).pool_status == "public"
    assert count(session, NotifyLog) == 2  # ledger keeps the payload for replay


# -------------------------------------------------------------- cycle / config

def test_cycle_key_uses_shanghai_time(session: Session) -> None:
    # 2026-12-01 16:30 UTC == 2026-12-02 00:30 Asia/Shanghai
    start = dt.datetime(2026, 12, 1, 16, 30, tzinfo=dt.UTC)
    assert cycle_key(start) == "202612020030"


def test_notify_log_records_the_shanghai_cycle_key(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=13, followed_days_ago=5.1)
    run(session, NOW)
    row = session.scalars(select(NotifyLog).where(NotifyLog.lead_id == lead.id)).one()
    expected_start = NOW - dt.timedelta(days=5.1)
    assert row.cycle_key == cycle_key(expected_start)
    assert row.kind == "warn"
    assert row.org_id == ORG


def test_pool_config_row_drives_the_thresholds(session: Session) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=10, warn_days=8, reclaim_block_days=20))
    session.commit()
    make_lead(session, name="EightAndHalf", assigned_days_ago=8.5)
    make_lead(session, name="Eleven", assigned_days_ago=11)
    notifier = NotifyStub()
    stats = run(session, NOW, notifier=notifier)
    assert stats["warned"] == 1
    assert stats["recycled"] == 1
    row = session.scalars(select(Lead).where(Lead.company_name == "Eleven")).one()
    assert row.reclaim_blocked_until == NOW + dt.timedelta(days=20)


def test_each_org_uses_its_own_pool_config(session: Session) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=7, warn_days=5, reclaim_block_days=15))
    session.add(PoolConfigRow(org_id=ORG2, recycle_days=30, warn_days=28, reclaim_block_days=15))
    session.commit()
    ours = make_lead(session, name="Ours", assigned_days_ago=8)
    theirs = make_lead(session, name="Theirs", assigned_days_ago=8, org=ORG2, owner="han")
    stats = run(session, NOW)
    assert stats["recycled"] == 1
    assert get(session, ours.id).pool_status == "public"
    assert get(session, theirs.id).pool_status == "owned"


def test_invalid_config_falls_back_to_defaults(session: Session) -> None:
    # warn >= recycle would mean the 5-day notice never fires.
    session.add(PoolConfigRow(org_id=ORG, recycle_days=7, warn_days=9, reclaim_block_days=15))
    session.commit()
    make_lead(session, assigned_days_ago=5.5)
    assert run(session, NOW)["warned"] == 1


def test_explicit_override_wins_for_backfill(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=8)
    assert run(session, NOW, recycle_days=10, warn_days=8)["recycled"] == 0
    assert get(session, lead.id).pool_status == "owned"
    assert run(session, NOW, recycle_days=7, warn_days=5)["recycled"] == 1


# ------------------------------------------------------------------- batching

def test_batches_commit_every_500(session: Session) -> None:
    for i in range(501):
        make_lead(session, name=f"Lead {i:03d}", assigned_days_ago=9, flush=False)
    session.commit()
    stats = run(session, NOW)
    assert stats["scanned"] == 501
    assert stats["recycled"] == 501
    assert stats["batches"] == 2
    assert count(session, OwnershipLog) == 501
    assert count(session, NotifyLog) == 1002


def test_exactly_500_rows_is_one_batch(session: Session) -> None:
    for i in range(500):
        make_lead(session, name=f"Lead {i:03d}", assigned_days_ago=9, flush=False)
    session.commit()
    stats = run(session, NOW)
    assert stats["recycled"] == 500
    assert stats["batches"] == 1


def test_custom_batch_size_is_honoured(session: Session) -> None:
    for i in range(5):
        make_lead(session, name=f"Small {i}", assigned_days_ago=9, flush=False)
    session.commit()
    assert run(session, NOW, batch_size=2)["batches"] == 3


def test_recycle_count_increments_from_the_existing_value(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=8, recycle_count=2)
    run(session, NOW)
    assert get(session, lead.id).recycle_count == 3


def test_naive_now_is_rejected(session: Session) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        run(session, dt.datetime(2026, 12, 6, 3, 0))


def test_future_dated_lead_is_skipped_not_recycled(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=-2)  # assigned_at in the future
    stats = run(session, NOW)
    assert stats["scanned"] == 1
    assert stats["skipped"] == 1
    assert stats["recycled"] == 0
    assert get(session, lead.id).pool_status == "owned"
