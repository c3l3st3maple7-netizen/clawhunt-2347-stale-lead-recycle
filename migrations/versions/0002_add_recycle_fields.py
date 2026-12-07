"""recycle fields, notify ledger and scan index (ticket S3-SALES-008)

Revision ID: 0002_recycle_fields
Revises: 0001_baseline
Create Date: 2026-12-06 10:05:00

Adds the two columns this ticket owns, backfills NULL recycle_count (a NULL
would make recycle_count+1 raise), creates the idempotency ledger
sales_notify_log, and replaces the org-leading index with a scan-friendly one.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_recycle_fields"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sales_lead", sa.Column("recycled_from_owner_id", sa.String(length=64), nullable=True))
    op.add_column("sales_lead", sa.Column("reclaim_blocked_until", sa.DateTime(timezone=True), nullable=True))

    # Existing rows may predate the column; NULL + 1 is an error in Python.
    op.execute("UPDATE sales_lead SET recycle_count = 0 WHERE recycle_count IS NULL")
    op.alter_column(
        "sales_lead",
        "recycle_count",
        existing_type=sa.Integer(),
        nullable=False,
        server_default=sa.text("0"),
    )

    op.create_index(
        "ix_sales_lead_recycle_scan",
        "sales_lead",
        ["pool_status", "stage", "assigned_at"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "sales_notify_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "lead_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_lead.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("cycle_key", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("lead_id", "kind", "cycle_key", name="uq_notify_per_cycle"),
    )
    op.create_index("ix_sales_notify_log_org_time", "sales_notify_log", ["org_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_sales_notify_log_org_time", table_name="sales_notify_log")
    op.drop_table("sales_notify_log")
    op.drop_index("ix_sales_lead_recycle_scan", table_name="sales_lead")
    op.alter_column("sales_lead", "recycle_count", existing_type=sa.Integer(), nullable=True, server_default=None)
    op.drop_column("sales_lead", "reclaim_blocked_until")
    op.drop_column("sales_lead", "recycled_from_owner_id")
