"""Migration chain must be the single source of the schema and match the models."""
from __future__ import annotations

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text

from app.models import Base

ROOT = Path(__file__).resolve().parents[1]


def test_single_alembic_head() -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, heads
    assert heads[0] == "0002_recycle_fields"


def test_models_match_the_migrated_schema(engine: Engine) -> None:
    """No drift between ORM models and `alembic upgrade head`."""
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == []


def test_recycle_columns_are_timestamptz(engine: Engine) -> None:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'sales_lead' "
                "AND column_name IN ('recycled_from_owner_id', 'reclaim_blocked_until') "
                "ORDER BY column_name"
            )
        ).all()
    assert rows == [
        ("reclaim_blocked_until", "timestamp with time zone", "YES"),
        ("recycled_from_owner_id", "character varying", "YES"),
    ]


def test_notify_ledger_has_the_idempotency_constraint(engine: Engine) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT string_agg(a.attname, ',' ORDER BY a.attnum) "
                "FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
                "WHERE c.conname = 'uq_notify_per_cycle'"
            )
        ).first()
    assert row is not None
    assert row[0] == "lead_id,kind,cycle_key"


def test_recycle_scan_index_is_partial(engine: Engine) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE indexname = 'ix_sales_lead_recycle_scan'"
            )
        ).first()
    assert row is not None
    assert "pool_status" in row[0]
    assert "deleted_at IS NULL" in row[0]


def test_notify_log_cascades_with_the_lead(engine: Engine) -> None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT confdeltype FROM pg_constraint "
                "WHERE conrelid = 'sales_notify_log'::regclass AND contype = 'f'"
            )
        ).first()
    assert row == ("c",)  # ON DELETE CASCADE
