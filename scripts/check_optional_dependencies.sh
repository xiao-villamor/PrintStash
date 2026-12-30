#!/usr/bin/env bash
# Keep optional database drivers out of the core dependency set. Runs from backend/.
set -euo pipefail

core_dependencies=$(uv export --no-dev --frozen) || exit $?
if [[ "$core_dependencies" == *aiosqlite* ]]; then
  echo "aiosqlite leaked into the core dependency set"
  exit 1
fi
if grep -E '^name = "(asyncpg|psycopg2-binary)"' uv.lock; then
  echo "a retired PostgreSQL driver remains in uv.lock"
  exit 1
else
  grep_status=$?
  if (( grep_status != 1 )); then
    exit "$grep_status"
  fi
fi
