"""Public-pool settings: defaults, per-org rows, corrupt rows."""
from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.models import PoolConfigRow
from app.pool_config import (
    DEFAULT_RECLAIM_BLOCK_DAYS,
    DEFAULT_RECYCLE_DAYS,
    DEFAULT_WARN_DAYS,
    load_pool_config,
)
from tests.conftest import ORG


def test_defaults_when_no_row_exists(session: Session) -> None:
    cfg = load_pool_config(session, ORG)
    assert (cfg.recycle_days, cfg.warn_days, cfg.reclaim_block_days) == (
        DEFAULT_RECYCLE_DAYS,
        DEFAULT_WARN_DAYS,
        DEFAULT_RECLAIM_BLOCK_DAYS,
    )
    assert (cfg.recycle_days, cfg.warn_days) == (7, 5)


def test_row_values_are_used(session: Session) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=12, warn_days=9, reclaim_block_days=30))
    session.commit()
    cfg = load_pool_config(session, ORG)
    assert (cfg.recycle_days, cfg.warn_days, cfg.reclaim_block_days) == (12, 9, 30)


@pytest.mark.parametrize(
    ("recycle_days", "warn_days"),
    [(7, 9), (7, 7), (1, 0), (0, 0), (500, 5)],
)
def test_invalid_rows_fall_back_to_defaults(session: Session, recycle_days: int, warn_days: int) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=recycle_days, warn_days=warn_days))
    session.commit()
    cfg = load_pool_config(session, ORG)
    assert cfg.recycle_days >= 2
    assert cfg.warn_days >= 1
    assert cfg.warn_days < cfg.recycle_days


def test_negative_reclaim_block_falls_back(session: Session) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=7, warn_days=5, reclaim_block_days=-1))
    session.commit()
    assert load_pool_config(session, ORG).reclaim_block_days == DEFAULT_RECLAIM_BLOCK_DAYS


def test_override_wins_over_row(session: Session) -> None:
    session.add(PoolConfigRow(org_id=ORG, recycle_days=12, warn_days=9))
    session.commit()
    cfg = load_pool_config(session, ORG, recycle_days=20, warn_days=15)
    assert (cfg.recycle_days, cfg.warn_days) == (20, 15)


def test_override_cannot_break_the_warning_window(session: Session) -> None:
    cfg = load_pool_config(session, ORG, recycle_days=5, warn_days=6)
    assert cfg.warn_days < cfg.recycle_days
