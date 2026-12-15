#!/usr/bin/env bash
# Serve the production build through the shipped nginx configuration, the way
# the bundled image does, behind a TLS reverse proxy like a self-hosted
# deployment. The browser therefore sees the real service worker, the real
# security headers and the real OAuth routing on an HTTPS origin.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
REPO_DIR="$(cd "$FRONTEND_DIR/.." && pwd)"
STATE_DIR="${PLAYWRIGHT_MCP_STATE_DIR:-$FRONTEND_DIR/tests/e2e-real/.mcp-oauth}"
TLS_PORT="${PLAYWRIGHT_MCP_PORT:-3450}"
INNER_PORT="${PLAYWRIGHT_MCP_INNER_PORT:-3451}"
API_PORT="${PLAYWRIGHT_MCP_API_PORT:-8450}"

rm -rf "$STATE_DIR"
mkdir -p "$STATE_DIR/nginx" "$STATE_DIR/tls"
cd "$FRONTEND_DIR"
./node_modules/.bin/vite build --outDir "$STATE_DIR/dist" --emptyOutDir --logLevel warn
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=127.0.0.1" \
  -addext "subjectAltName=IP:127.0.0.1" \
  -keyout "$STATE_DIR/tls/key.pem" -out "$STATE_DIR/tls/cert.pem" 2>/dev/null
chmod 0644 "$STATE_DIR/tls/key.pem" "$STATE_DIR/tls/cert.pem"

python3 - "$REPO_DIR" "$STATE_DIR/nginx" "$TLS_PORT" "$INNER_PORT" "$API_PORT" <<'CONFIG'
import sys
from pathlib import Path

repo, output, tls_port, inner_port, api_port = sys.argv[1:]
repo, output = Path(repo), Path(output)
server = (
    (repo / "frontend/nginx.conf")
    .read_text()
    .replace("listen 3000;", f"listen {inner_port};")
    .replace("${NGINX_CLIENT_MAX_BODY_SIZE}", "528m")
    .replace("http://api:8000", f"http://127.0.0.1:{api_port}")
)
# The outer proxy terminates TLS and forwards everything to the bundled nginx.
proxy = f"""
server {{
  listen {tls_port} ssl;
  server_name 127.0.0.1;
  ssl_certificate /tls/cert.pem;
  ssl_certificate_key /tls/key.pem;
  location / {{
    proxy_pass http://127.0.0.1:{inner_port};
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_buffering off;
  }}
}}
"""
(output / "server.conf").write_text(server + proxy)
(output / "nginx.conf").write_text(
    (repo / "backend/unified/nginx.conf")
    .read_text()
    .replace("/tmp/printstash-nginx-server.conf", "/printstash/server.conf")
)
CONFIG

CONTAINER="printstash-mcp-oauth-${TLS_PORT}"
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
cleanup() { docker rm -f "$CONTAINER" >/dev/null 2>&1 || true; }
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
docker run --rm --network host --name "$CONTAINER" \
  --mount "type=bind,source=$STATE_DIR/dist,target=/usr/share/nginx/html,readonly" \
  --mount "type=bind,source=$STATE_DIR/nginx,target=/printstash,readonly" \
  --mount "type=bind,source=$STATE_DIR/tls,target=/tls,readonly" \
  --mount "type=bind,source=$FRONTEND_DIR/security-headers.conf,target=/etc/nginx/security-headers.conf,readonly" \
  "${NGINX_TEST_IMAGE:-nginxinc/nginx-unprivileged:alpine}" \
  nginx -c /printstash/nginx.conf -g 'daemon off;' &
wait $!
