"""baseline: CRM core tables the recycle job reads (upstream schema)

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-06 10:00:00

These tables are owned by the CRM core / pool-settings tickets; the baseline is
reproduced here (fictional data only, unified id/org_id/site_id/audit columns)
so the repository can be provisioned and tested from scratch. This ticket does
not change them except in 0002.

The partial index starts with pool_status on purpose: the job scans every org,
so an org_id-leading index would not be usable for its query.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sales_lead",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_name", sa.String(length=200), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False, server_default=sa.text("'new'")),
        sa.Column("owner_id", sa.String(length=64), nullable=True),
        sa.Column("pool_status", sa.String(length=16), nullable=False, server_default=sa.text("'owned'")),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_follow_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recycle_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "sales_ownership_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "lead_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_lead.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("from_owner", sa.String(length=64), nullable=True),
        sa.Column("to_owner", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sales_ownership_log_lead", "sales_ownership_log", ["lead_id", "created_at"])

    op.create_table(
        "sales_team_member",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("manager_id", sa.String(length=64), nullable=False),
    )

    op.create_table(
        "sales_pool_config",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("recycle_days", sa.Integer(), nullable=False, server_default=sa.text("7")),
        sa.Column("warn_days", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("reclaim_block_days", sa.Integer(), nullable=False, server_default=sa.text("15")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("sales_pool_config")
    op.drop_table("sales_team_member")
    op.drop_index("ix_sales_ownership_log_lead", table_name="sales_ownership_log")
    op.drop_table("sales_ownership_log")
    op.drop_table("sales_lead")
