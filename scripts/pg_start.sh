#!/bin/sh
# Start a PostgreSQL 16 cluster on TCP 127.0.0.1 with SCRAM password auth.
# Portable: uses pg_config when present, else PG_BIN/PG_LIB (this workspace
# ships an unprivileged build under bounty-work/.pg16).
set -eu
cd "$(dirname "$0")/.."

BASE=${PG_BASE:-$PWD/.pgdata}
PORT=${PG_PORT:-55627}
DB=${PG_DB:-qa}
DB_USER=${PG_USER:-postgres}
PASS=${PG_PASSWORD:-poc_local_pw}

if [ -z "${PG_BIN:-}" ]; then
  if command -v pg_config >/dev/null 2>&1; then
    PG_BIN=$(pg_config --bindir)
    PG_LIB=$(pg_config --libdir)
  else
    PG_BIN=/workspace/bounty-work/.pg16/root/bin
    PG_LIB=/workspace/bounty-work/.pg16/root/lib
  fi
fi
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

if "$PG_BIN/pg_ctl" -D "$BASE/data" status >/dev/null 2>&1; then
  echo "postgres: already running on port $PORT"
else
  mkdir -p "$BASE/sock"
  if [ ! -s "$BASE/data/PG_VERSION" ]; then
    printf '%s' "$PASS" > "$BASE/pw"
    "$PG_BIN/initdb" -D "$BASE/data" -U "$DB_USER" --auth-host=scram-sha-256 \
      --auth-local=scram-sha-256 --pwfile="$BASE/pw" -E UTF8 --locale=C >/dev/null 2>&1 \
      || cp -a "${PG_TEMPLATE:-/workspace/bounty-work/.pgt/data}" "$BASE/data"
  fi
  rm -f "$BASE/data/postmaster.pid"
  "$PG_BIN/pg_ctl" -D "$BASE/data" -o "-p $PORT -k $BASE/sock -c listen_addresses=127.0.0.1 \
    -c fsync=off -c max_connections=100 -c password_encryption=scram-sha-256" \
    -l "$BASE/server.log" -w -t 60 start >/dev/null
fi

export PGPASSWORD="$PASS"
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password,
                     dbname="postgres", autocommit=True) as conn:
    exists = conn.execute("select 1 from pg_database where datname = %s", (db,)).fetchone()
    if not exists:
        conn.execute(f'CREATE DATABASE "{db}"')
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password, dbname=db) as conn:
    print("postgres:", conn.execute("select version()").fetchone()[0])
PY
