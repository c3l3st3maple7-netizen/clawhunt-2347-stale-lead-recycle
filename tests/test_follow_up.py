"""Valid-follow-up gate: channel, content length, 48-hour window."""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy.orm import Session

from app.follow_up import FOLLOW_UP_CHANNELS, InvalidFollowUp, record_follow_up, validate_follow_up
from app.models import Lead
from app.service import run
from tests.conftest import NOW, make_lead

SUBMITTED = NOW


def test_valid_follow_up_moves_the_timer(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=6)
    occurred = SUBMITTED - dt.timedelta(hours=2)
    result = record_follow_up(
        lead,
        channel="phone",
        content="电话沟通，客户确认下周安排到访参观。",
        occurred_at=occurred,
        submitted_at=SUBMITTED,
    )
    assert result == occurred
    assert lead.last_follow_up_at == occurred


@pytest.mark.parametrize("channel", sorted(FOLLOW_UP_CHANNELS))
def test_all_four_channels_are_accepted(channel: str) -> None:
    validate_follow_up(
        channel=channel,
        content="与客户确认预算与到访时间。",
        occurred_at=SUBMITTED - dt.timedelta(hours=1),
        submitted_at=SUBMITTED,
    )


def test_unsupported_channel_is_rejected() -> None:
    with pytest.raises(InvalidFollowUp, match="unsupported channel"):
        validate_follow_up(
            channel="email",
            content="邮件沟通，客户回复了下周的安排。",
            occurred_at=SUBMITTED,
            submitted_at=SUBMITTED,
        )


def test_nine_characters_is_rejected() -> None:
    with pytest.raises(InvalidFollowUp, match="10 characters"):
        validate_follow_up(
            channel="wechat", content="123456789", occurred_at=SUBMITTED, submitted_at=SUBMITTED
        )


def test_ten_characters_is_accepted() -> None:
    validate_follow_up(
        channel="wechat", content="1234567890", occurred_at=SUBMITTED, submitted_at=SUBMITTED
    )


def test_whitespace_padding_does_not_count() -> None:
    with pytest.raises(InvalidFollowUp, match="10 characters"):
        validate_follow_up(
            channel="wechat",
            content="  123456789  ",
            occurred_at=SUBMITTED,
            submitted_at=SUBMITTED,
        )


def test_exactly_48_hours_back_is_accepted() -> None:
    validate_follow_up(
        channel="phone",
        content="客户来电询问报价细节。",
        occurred_at=SUBMITTED - dt.timedelta(hours=48),
        submitted_at=SUBMITTED,
    )


def test_48_hours_and_one_second_back_is_rejected() -> None:
    with pytest.raises(InvalidFollowUp, match="48 hours"):
        validate_follow_up(
            channel="phone",
            content="客户来电询问报价细节。",
            occurred_at=SUBMITTED - dt.timedelta(hours=48, seconds=1),
            submitted_at=SUBMITTED,
        )


def test_future_occurrence_is_rejected() -> None:
    with pytest.raises(InvalidFollowUp, match="future"):
        validate_follow_up(
            channel="onsite_visit",
            content="上门拜访，客户现场确认了需求。",
            occurred_at=SUBMITTED + dt.timedelta(hours=1),
            submitted_at=SUBMITTED,
        )


def test_naive_timestamp_is_rejected() -> None:
    with pytest.raises(InvalidFollowUp, match="timezone-aware"):
        validate_follow_up(
            channel="phone",
            content="客户来电询问报价细节。",
            occurred_at=dt.datetime(2026, 12, 6, 1, 0),
            submitted_at=SUBMITTED,
        )


def test_invalid_attempt_leaves_the_timer_untouched(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=6)
    before = lead.last_follow_up_at
    with pytest.raises(InvalidFollowUp):
        record_follow_up(
            lead,
            channel="phone",
            content="太短",
            occurred_at=SUBMITTED,
            submitted_at=SUBMITTED,
        )
    assert lead.last_follow_up_at == before


def test_recycled_lead_rejects_follow_up(session: Session) -> None:
    lead = make_lead(session, assigned_days_ago=8)
    run(session, NOW)
    session.expire_all()
    refreshed = session.get(Lead, lead.id)
    assert refreshed is not None
    with pytest.raises(InvalidFollowUp, match="not owned"):
        record_follow_up(
            refreshed,
            channel="phone",
            content="客户来电询问报价细节。",
            occurred_at=SUBMITTED,
            submitted_at=SUBMITTED,
        )


def test_soft_deleted_lead_rejects_follow_up(session: Session) -> None:
    lead = make_lead(session, deleted=True)
    with pytest.raises(InvalidFollowUp, match="soft-deleted"):
        record_follow_up(
            lead,
            channel="phone",
            content="客户来电询问报价细节。",
            occurred_at=SUBMITTED,
            submitted_at=SUBMITTED,
        )


def test_valid_follow_up_prevents_recycle(session: Session) -> None:
    """A day-6 valid follow-up restarts the 7-day countdown."""
    lead = make_lead(session, assigned_days_ago=6.5)
    record_follow_up(
        lead,
        channel="wechat",
        content="微信沟通，客户下周确认合同条款。",
        occurred_at=NOW - dt.timedelta(hours=1),
        submitted_at=NOW,
    )
    session.commit()
    stats = run(session, NOW + dt.timedelta(hours=2))
    assert stats["recycled"] == 0
    assert stats["warned"] == 0
    session.expire_all()
    refreshed = session.get(Lead, lead.id)
    assert refreshed is not None and refreshed.pool_status == "owned"
