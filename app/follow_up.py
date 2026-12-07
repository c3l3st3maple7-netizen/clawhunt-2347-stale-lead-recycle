"""Valid-follow-up gate (有效跟进).

Only a valid follow-up refreshes ``sales_lead.last_follow_up_at``, which is the
timer the recycle job reads. Spec:

* channel ∈ 电话 / 微信 / 上门拜访 / 到访参观 (phone / wechat / onsite / walk-in)
* content ≥ 10 characters (after trimming whitespace)
* occurred_at not earlier than 48 hours before the submission time

This module is the single place that decides "valid", so the follow-up endpoint
and any importer share one rule set. An invalid attempt raises
``InvalidFollowUp`` and leaves ``last_follow_up_at`` untouched.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Final

from app.models import Lead

log = logging.getLogger(__name__)

#: Channel codes accepted by the spec, with the Chinese label used in messages.
FOLLOW_UP_CHANNELS: Final[dict[str, str]] = {
    "phone": "电话",
    "wechat": "微信",
    "onsite_visit": "上门拜访",
    "walk_in_visit": "到访参观",
}

MIN_CONTENT_LENGTH: Final[int] = 10
MAX_BACKDATE: Final[dt.timedelta] = dt.timedelta(hours=48)
#: Small tolerance so clock skew between app servers does not reject "now".
MAX_FUTURE_SKEW: Final[dt.timedelta] = dt.timedelta(minutes=5)


class InvalidFollowUp(ValueError):
    """Raised when a follow-up must not refresh the recycle timer."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _aware(value: dt.datetime, field: str) -> dt.datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidFollowUp(f"{field} must be timezone-aware")
    return value.astimezone(dt.UTC)


def validate_follow_up(
    *,
    channel: str,
    content: str,
    occurred_at: dt.datetime,
    submitted_at: dt.datetime,
) -> None:
    """Raise ``InvalidFollowUp`` unless the attempt is a valid follow-up."""
    if channel not in FOLLOW_UP_CHANNELS:
        raise InvalidFollowUp(f"unsupported channel: {channel!r}")
    if len(content.strip()) < MIN_CONTENT_LENGTH:
        raise InvalidFollowUp(f"content shorter than {MIN_CONTENT_LENGTH} characters")
    occurred = _aware(occurred_at, "occurred_at")
    submitted = _aware(submitted_at, "submitted_at")
    if occurred < submitted - MAX_BACKDATE:
        raise InvalidFollowUp("occurred_at is more than 48 hours before submitted_at")
    if occurred > submitted + MAX_FUTURE_SKEW:
        # A future timestamp would silently push the recycle timer forward.
        raise InvalidFollowUp("occurred_at is in the future")


def record_follow_up(
    lead: Lead,
    *,
    channel: str,
    content: str,
    occurred_at: dt.datetime,
    submitted_at: dt.datetime,
) -> dt.datetime:
    """Validate a follow-up and, if valid, move the recycle timer.

    Returns the new ``last_follow_up_at``. Raises ``InvalidFollowUp`` for an
    invalid attempt, a deleted lead, or a lead that is no longer owned (it was
    recycled meanwhile, so its timer is irrelevant).
    """
    validate_follow_up(
        channel=channel, content=content, occurred_at=occurred_at, submitted_at=submitted_at
    )
    if lead.deleted_at is not None:
        raise InvalidFollowUp("lead is soft-deleted")
    if lead.pool_status != "owned" or not lead.owner_id:
        raise InvalidFollowUp("lead is not owned (already in the public pool)")

    occurred = _aware(occurred_at, "occurred_at")
    lead.last_follow_up_at = occurred
    lead.updated_at = _aware(submitted_at, "submitted_at")
    log.info("valid follow-up lead=%s channel=%s occurred_at=%s", lead.id, channel, occurred.isoformat())
    return occurred
