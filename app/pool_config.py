"""Public-pool settings (公海参数) reader with safe defaults.

The settings themselves are maintained by the pool-settings ticket; this job
only reads them. Missing row -> platform defaults (7 / 5 / 15). A corrupt row
(warn >= recycle, non-positive days) must never stop the job or silently
disable the warning: each invalid field falls back to its default and is logged.
"""
from __future__ import annotations

import dataclasses
import logging
import uuid

from sqlalchemy.orm import Session

from app.models import PoolConfigRow

log = logging.getLogger(__name__)

DEFAULT_RECYCLE_DAYS = 7
DEFAULT_WARN_DAYS = 5
DEFAULT_RECLAIM_BLOCK_DAYS = 15

MAX_DAYS = 365


@dataclasses.dataclass(frozen=True)
class PoolConfig:
    recycle_days: int = DEFAULT_RECYCLE_DAYS
    warn_days: int = DEFAULT_WARN_DAYS
    reclaim_block_days: int = DEFAULT_RECLAIM_BLOCK_DAYS


DEFAULT_CONFIG = PoolConfig()


def _sanitize(name: str, value: object, *, minimum: int, default: int, org_id: uuid.UUID) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= MAX_DAYS:
        return value
    log.error("pool config %s=%r invalid for org=%s; using default %s", name, value, org_id, default)
    return default


def load_pool_config(
    session: Session,
    org_id: uuid.UUID,
    *,
    recycle_days: int | None = None,
    warn_days: int | None = None,
    reclaim_block_days: int | None = None,
) -> PoolConfig:
    """Read the org's pool settings, applying explicit overrides on top.

    Explicit arguments exist for operational back-fills and tests; in normal
    runs all three are ``None`` and the org row (or the defaults) decides.
    """
    row = session.get(PoolConfigRow, org_id)
    cfg = PoolConfig(
        recycle_days=_sanitize(
            "recycle_days",
            row.recycle_days if row is not None else DEFAULT_RECYCLE_DAYS,
            minimum=2,
            default=DEFAULT_RECYCLE_DAYS,
            org_id=org_id,
        ),
        warn_days=_sanitize(
            "warn_days",
            row.warn_days if row is not None else DEFAULT_WARN_DAYS,
            minimum=1,
            default=DEFAULT_WARN_DAYS,
            org_id=org_id,
        ),
        reclaim_block_days=_sanitize(
            "reclaim_block_days",
            row.reclaim_block_days if row is not None else DEFAULT_RECLAIM_BLOCK_DAYS,
            minimum=0,
            default=DEFAULT_RECLAIM_BLOCK_DAYS,
            org_id=org_id,
        ),
    )

    if recycle_days is not None:
        cfg = dataclasses.replace(
            cfg, recycle_days=_sanitize(
                "recycle_days", recycle_days, minimum=2, default=DEFAULT_RECYCLE_DAYS, org_id=org_id
            )
        )
    if warn_days is not None:
        cfg = dataclasses.replace(
            cfg, warn_days=_sanitize(
                "warn_days", warn_days, minimum=1, default=DEFAULT_WARN_DAYS, org_id=org_id
            )
        )
    if reclaim_block_days is not None:
        cfg = dataclasses.replace(
            cfg, reclaim_block_days=_sanitize(
                "reclaim_block_days",
                reclaim_block_days,
                minimum=0,
                default=DEFAULT_RECLAIM_BLOCK_DAYS,
                org_id=org_id,
            )
        )

    if cfg.warn_days >= cfg.recycle_days:
        # A warning at/after the recycle point would never fire, which silently
        # removes the "2 天后将回收" notice the acceptance criteria require.
        log.error(
            "warn_days=%s >= recycle_days=%s for org=%s; falling back to %s/%s",
            cfg.warn_days,
            cfg.recycle_days,
            org_id,
            DEFAULT_RECYCLE_DAYS,
            DEFAULT_WARN_DAYS,
        )
        cfg = dataclasses.replace(
            cfg, recycle_days=DEFAULT_RECYCLE_DAYS, warn_days=DEFAULT_WARN_DAYS
        )
    return cfg
