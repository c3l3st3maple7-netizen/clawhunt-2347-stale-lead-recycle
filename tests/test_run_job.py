"""End-to-end check of the production entry point (python -m scripts.run_job)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Lead
from tests.conftest import make_lead

ROOT = Path(__file__).resolve().parents[1]


def _run(env_url: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": env_url}
    return subprocess.run(
        [sys.executable, "-m", "scripts.run_job"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_entry_point_recycles_and_logs_the_counts(session: Session) -> None:
    make_lead(session, name="Cli Lead", assigned_days_ago=8)
    proc = _run(os.environ["DATABASE_URL"])
    assert proc.returncode == 0, proc.stderr
    assert "recycle_stale_leads start" in proc.stderr
    assert "scanned=1 warned=0 recycled=1 skipped=0 batches=1" in proc.stderr
    assert "elapsed_ms=" in proc.stderr

    session.expire_all()
    row = session.scalars(select(Lead)).one()
    assert row.pool_status == "public"


def test_entry_point_exits_non_zero_when_the_database_is_down(session: Session) -> None:
    proc = _run("postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:1/qa")
    assert proc.returncode == 1
    assert "recycle_stale_leads failed" in proc.stderr
