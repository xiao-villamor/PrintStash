#!/bin/bash
# Start the PrintStash dev stack
#
#   ./dev_start.sh              ports 8000 and 3000
#   ./dev_start.sh --any-port   two free ports, so several checkouts run side by side
#
# PRINTSTASH_API_PORT and PRINTSTASH_WEB_PORT name the ports instead.
set -e

API_PORT="${PRINTSTASH_API_PORT:-8000}"
WEB_PORT="${PRINTSTASH_WEB_PORT:-3000}"
case "${1:-}" in
    "") ;;
    --any-port) API_PORT=0; WEB_PORT=0 ;;
    *) echo "usage: ./dev_start.sh [--any-port]" >&2; exit 2 ;;
esac

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

stop_servers() {
    local pid
    for pid in $(jobs -pr); do
        kill -TERM "$pid" 2>/dev/null || true
    done
    wait
}

trap stop_servers EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

cd "$ROOT_DIR/backend"

PORTS="$(.venv/bin/python - "$API_PORT" "$WEB_PORT" <<'PY'
import socket
import sys

held = []
for port in map(int, sys.argv[1:]):
    sock = socket.socket()
    held.append(sock)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
    except OSError as error:
        sys.exit(f"Cannot start PrintStash on port {port}: {error}")
print(*(sock.getsockname()[1] for sock in held))
PY
)"
read -r API_PORT WEB_PORT <<< "$PORTS"

# Every app path (SQLite database included) lives under one directory.
mkdir -p _data/files _data/thumbs
export VAULT_DATA_ROOT=./_data

# The container's own first boot step: prepare the data root, then migrate.
.venv/bin/python -m app.db.migrate

.venv/bin/python -m uvicorn app.main:app --port "$API_PORT" &
BACKEND_PID=$!

# Wait for backend to be ready
deadline=$((SECONDS + 240))
until curl -fs --noproxy '*' --max-time 1 "http://127.0.0.1:$API_PORT/api/v1/health" > /dev/null; do
    if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
        wait "$BACKEND_PID"
        exit 1
    fi
    if (( SECONDS >= deadline )); then
        echo "The backend did not become ready" >&2
        exit 1
    fi
    sleep 1
done

cd "$ROOT_DIR/frontend"
VITE_API_URL="http://127.0.0.1:$API_PORT" ./node_modules/.bin/vite --host 127.0.0.1 --port "$WEB_PORT" --strictPort &
FRONTEND_PID=$!

echo "Backend  http://127.0.0.1:$API_PORT (PID $BACKEND_PID)"
echo "Frontend http://127.0.0.1:$WEB_PORT (PID $FRONTEND_PID)"

while kill -0 "$BACKEND_PID" && kill -0 "$FRONTEND_PID"; do
    sleep 1
done 2>/dev/null
if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    wait "$BACKEND_PID"
else
    wait "$FRONTEND_PID"
fi
