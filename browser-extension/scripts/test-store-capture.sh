#!/usr/bin/env bash
# Install the exact store ZIP in Chrome against each supported server generation.
set -euo pipefail

version="$(node -p "require('./package.json').version")"
zip="${1:-.output/printstash-browser-extension-${version}-chrome.zip}"
chrome="${PRINTSTASH_EXTENSION_BROWSER_BINARY:-}"
if [[ -z "$chrome" ]]; then
  chrome="$(command -v google-chrome || command -v google-chrome-stable || command -v chromium || true)"
fi
chromedriver="${PRINTSTASH_EXTENSION_CHROMEDRIVER:-$(command -v chromedriver || true)}"
[[ -x "$chrome" && -x "$chromedriver" ]] || {
  echo "Chrome and matching ChromeDriver are required for the store capture test." >&2
  exit 1
}
test -f "$zip" || { echo "Chrome Web Store ZIP not found: $zip" >&2; exit 1; }

scratch="$(mktemp -d)"
container=""
driver_pid=""
cleanup() {
  result="$?"
  if [[ "$result" != 0 ]]; then
    if [[ -n "$container" ]]; then docker logs --tail 100 "$container" >&2 || true; fi
    if [[ -f "$scratch/chromedriver.log" ]]; then cat "$scratch/chromedriver.log" >&2; fi
  fi
  if [[ -n "$container" ]]; then docker rm -fv "$container" >/dev/null || true; fi
  if [[ -n "$driver_pid" ]]; then kill "$driver_pid" 2>/dev/null || true; fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
unzip -q "$zip" -d "$scratch/extension"

"$chromedriver" --port=0 >"$scratch/chromedriver.log" 2>&1 &
driver_pid="$!"
driver_port=""
for attempt in {1..20}; do
  driver_port="$(sed -n 's/^ChromeDriver was started successfully on port \([0-9][0-9]*\)\.$/\1/p' "$scratch/chromedriver.log")"
  if [[ -n "$driver_port" ]]; then break; fi
  kill -0 "$driver_pid"
  sleep 1
done
test -n "$driver_port"

export PRINTSTASH_EXTENSION_BROWSER_BINARY="$chrome"
export PRINTSTASH_EXTENSION_BROWSER_NAME=chrome
export PRINTSTASH_EXTENSION_WEBDRIVER_HOST=127.0.0.1
export PRINTSTASH_EXTENSION_WEBDRIVER_PORT="$driver_port"
export PRINTSTASH_EXTENSION_WEBDRIVER_PATH=/
export PRINTSTASH_EXTENSION_DIST="$scratch/extension"

for release in 0.15.1 0.16.0 0.17.0 0.17.1; do
  echo "Testing $zip against PrintStash $release"
  container="$(docker run --detach --publish 127.0.0.1::3000 \
    --env VAULT_SETUP_MODE=trusted_network "ghcr.io/xiao-villamor/printstash:$release")"
  vault="http://$(docker port "$container" 3000/tcp)"
  for attempt in {1..90}; do
    if curl --fail --silent "$vault/api/v1/health" \
      | jq -e '.status == "ok" and .name == "PrintStash"' >/dev/null; then
      break
    fi
    if [[ "$attempt" == 90 ]]; then exit 1; fi
    sleep 1
  done
  PRINTSTASH_EXTENSION_CAPTURE_BASE_URL="$vault" \
    PRINTSTASH_EXTENSION_CAPTURE_VERSION="$release" \
    PRINTSTASH_EXTENSION_USER_DATA_DIR="$scratch/profile-$release" \
    pnpm test:e2e --logLevel warn --spec tests/store/capture.e2e.ts
  docker rm -fv "$container" >/dev/null
  container=""
done
