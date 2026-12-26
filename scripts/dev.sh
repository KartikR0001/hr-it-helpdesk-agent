#!/usr/bin/env bash
# Run everything without Docker: a throwaway Postgres (from the dev dependencies),
# the MCP server and the app. Needs uv and a running Ollama.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  from_shell=$(export -p) # these win over .env, so that LLM_MODEL=... scripts/dev.sh works
  set -a; . ./.env; set +a
  eval "$from_shell"
fi
export HELPDESK_DB_PASSWORD="${HELPDESK_DB_PASSWORD:-helpdesk-dev}"
export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-postgres-dev}"
export DATABASE_URL="postgresql://helpdesk:${HELPDESK_DB_PASSWORD}@127.0.0.1:5433/helpdesk"
export MCP_URL="http://127.0.0.1:8001/mcp"
export OLLAMA_BASE_URL="http://127.0.0.1:11434"

# Anyone who can open this machine's localhost can log in as any employee: demo data only.
export DEMO_LOGIN="${DEMO_LOGIN:-true}"

uv sync --quiet
# A new signing secret on every start, unless .env sets one. Restarting then logs everyone out.
export TOKEN_SECRET="${TOKEN_SECRET:-$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')}"
bin=$(.venv/bin/python -c 'import pathlib, pixeltable_pgserver as p; print(pathlib.Path(p.__file__).parent / "pginstall/bin")')
data=.data/postgres

mcp_pid=""
cleanup() {
  [ -z "$mcp_pid" ] || kill "$mcp_pid" 2>/dev/null || true
  "$bin/pg_ctl" -D "$data" -m fast stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

start_postgres() {
  "$bin/pg_ctl" -D "$data" -l .data/postgres.log -w \
    -o "-p 5433 -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" start >/dev/null
}

if [ -d "$data" ]; then
  start_postgres
else
  echo "Creating the database..."
  mkdir -p .data
  "$bin/initdb" -D "$data" -U postgres --auth=scram-sha-256 --encoding=UTF8 \
    --pwfile=<(echo "$POSTGRES_PASSWORD") >/dev/null
  start_postgres
  export PGHOST=127.0.0.1 PGPORT=5433 PGUSER=postgres PGPASSWORD="$POSTGRES_PASSWORD"
  if ! { "$bin/createdb" helpdesk &&
    "$bin/psql" -q -v ON_ERROR_STOP=1 -d helpdesk -f db/01_schema.sql -f db/02_seed.sql; }; then
    cleanup
    rm -rf "$data"
    exit 1
  fi
  unset PGHOST PGPORT PGUSER PGPASSWORD
fi

.venv/bin/python mcp_server/server.py &
mcp_pid=$!
until curl -s -o /dev/null http://127.0.0.1:8001/mcp; do
  kill -0 "$mcp_pid" || exit 1
  sleep 0.3
done

echo "Starting the app on http://localhost:8000"
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
