"""PostgreSQL fixtures: schema comes from Alembic, never from create_all."""
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55627/qa")

from app.models import Lead, TeamMember  # noqa: E402

NOW = dt.datetime(2026, 12, 6, 3, 0, tzinfo=dt.UTC)  # 11:00 Asia/Shanghai
ORG = uuid.UUID(int=1)
ORG2 = uuid.UUID(int=9)
SITE = uuid.UUID(int=2)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = os.environ["DATABASE_URL"]
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture()
def session(engine: Engine) -> Iterator[Session]:
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE sales_notify_log, sales_ownership_log, sales_lead, "
                "sales_team_member, sales_pool_config RESTART IDENTITY CASCADE"
            )
        )
    with Session(engine) as sess:
        sess.add(TeamMember(org_id=ORG, owner_id="kim", manager_id="lee"))
        sess.add(TeamMember(org_id=ORG2, owner_id="han", manager_id="park"))
        sess.commit()
        yield sess


def make_lead(
    session: Session,
    *,
    name: str = "Fictional Lead",
    stage: str = "new",
    owner: str | None = "kim",
    assigned_days_ago: float | None = 6,
    followed_days_ago: float | None = None,
    pool: str = "owned",
    deleted: bool = False,
    org: uuid.UUID = ORG,
    recycle_count: int = 0,
    flush: bool = True,
) -> Lead:
    """Create a fictional lead whose timers are relative to the frozen NOW."""
    lead = Lead(
        org_id=org,
        site_id=SITE,
        company_name=name,
        stage=stage,
        owner_id=owner if pool == "owned" else None,
        pool_status=pool,
        assigned_at=None if assigned_days_ago is None else NOW - dt.timedelta(days=assigned_days_ago),
        last_follow_up_at=None if followed_days_ago is None else NOW - dt.timedelta(days=followed_days_ago),
        recycle_count=recycle_count,
        deleted_at=NOW - dt.timedelta(days=1) if deleted else None,
    )
    session.add(lead)
    if flush:
        session.commit()
    return lead
