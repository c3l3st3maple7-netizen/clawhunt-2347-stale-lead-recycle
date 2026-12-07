#!/bin/sh
# QA gate: real PostgreSQL 16 (TCP + SCRAM) when the PoC uses a DB, plus ruff + mypy + pytest.
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55627/qa}
if [ -x scripts/pg_start.sh ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi
"$PY" -m ruff check --force-exclude app tests scripts
"$PY" -m mypy app tests
"$PY" -m pytest "$@"
