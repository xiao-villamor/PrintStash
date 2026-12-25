#!/bin/bash
# Start the PrintStash dev stack
set -e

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

.venv/bin/python - <<'PY'
import socket
import sys

for port in (8000, 3000):
    with socket.socket() as sock:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
        except OSError as error:
            sys.exit(f"Cannot start PrintStash on port {port}: {error}")
PY

# Every app path (SQLite database included) lives under one directory.
mkdir -p _data/files _data/thumbs
export VAULT_DATA_ROOT=./_data

# The container's own first boot step: prepare the data root, then migrate.
.venv/bin/python -m app.db.migrate

.venv/bin/python -m uvicorn app.main:app --port 8000 &
BACKEND_PID=$!

# Wait for backend to be ready
deadline=$((SECONDS + 240))
until curl -fs --noproxy '*' --max-time 1 http://127.0.0.1:8000/api/v1/health > /dev/null; do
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
VITE_API_URL=http://127.0.0.1:8000 ./node_modules/.bin/vite --host 127.0.0.1 --port 3000 --strictPort &
FRONTEND_PID=$!

echo "Backend  http://127.0.0.1:8000 (PID $BACKEND_PID)"
echo "Frontend http://127.0.0.1:3000 (PID $FRONTEND_PID)"

while kill -0 "$BACKEND_PID" && kill -0 "$FRONTEND_PID"; do
    sleep 1
done 2>/dev/null
if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    wait "$BACKEND_PID"
else
    wait "$FRONTEND_PID"
fi
