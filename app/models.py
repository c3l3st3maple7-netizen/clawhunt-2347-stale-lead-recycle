"""ORM models for the stale-lead recycle job (PostgreSQL 16).

Tables marked *upstream* belong to the CRM core and the pool-settings ticket;
this ticket only reads/writes the columns it owns. The one table this ticket
introduces is ``sales_notify_log`` (idempotency ledger for warnings/recycles).
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> dt.datetime:
    """Timezone-aware current UTC time (never a naive datetime)."""
    return dt.datetime.now(dt.UTC)


class Base(DeclarativeBase):
    pass


class Lead(Base):
    """Sales lead. Upstream table; the recycle job owns three of its columns."""

    __tablename__ = "sales_lead"
    __table_args__ = (
        # The job scans every org, so the leading column must be pool_status,
        # not org_id (an org-leading index would not be usable here).
        Index(
            "ix_sales_lead_recycle_scan",
            "pool_status",
            "stage",
            "assigned_at",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    stage: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'new'"))
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pool_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'owned'"))
    assigned_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_follow_up_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recycle_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # -- owned by this ticket (migration 0002) --
    recycled_from_owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reclaim_blocked_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # -- audit columns required by the unified data convention --
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utcnow
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OwnershipLog(Base):
    """Append-only ownership history. Upstream table; we append action=recycle."""

    __tablename__ = "sales_ownership_log"
    __table_args__ = (Index("ix_sales_ownership_log_lead", "lead_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_lead.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    from_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    to_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotifyLog(Base):
    """Idempotency ledger: one row per (lead, kind, cycle).

    The unique constraint is what makes a second run (or a concurrent run)
    unable to deliver the same warning/recycle notice twice.
    """

    __tablename__ = "sales_notify_log"
    __table_args__ = (
        UniqueConstraint("lead_id", "kind", "cycle_key", name="uq_notify_per_cycle"),
        Index("ix_sales_notify_log_org_time", "org_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_lead.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    cycle_key: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TeamMember(Base):
    """Reporter → manager mapping, scoped per org (upstream table)."""

    __tablename__ = "sales_team_member"

    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    manager_id: Mapped[str] = mapped_column(String(64), nullable=False)


class PoolConfigRow(Base):
    """Public-pool settings per org (upstream ``公海设置`` table; read-only here).

    A missing row means "use platform defaults 7 / 5 / 15".
    """

    __tablename__ = "sales_pool_config"

    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    recycle_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("7"))
    warn_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))
    reclaim_block_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("15"))
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utcnow
    )
