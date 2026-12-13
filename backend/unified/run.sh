#!/bin/bash
# Supervisor of the all-in-one image, started as root by tini.
#
# The bundled go2rtc camera gateway parses media from the network, so it runs
# as its own reserved identity, never PUID:PGID, with a scrubbed environment
# and no access to PrintStash's data. Switching to that identity needs root, so
# it starts here, before the API entrypoint drops privileges. The entrypoint
# then repairs ownership, closes the data roots to other identities, drops to
# PUID:PGID, migrates and runs app.sh (nginx and the API). The gateway opens
# nothing until the API registers a stream, which happens only after that.
set -eu

# One-off operator commands (`docker run IMAGE <command>`) keep the API image's
# behaviour: they run as PUID:PGID after migrations, without the services.
if [ "$#" -gt 0 ]; then
  exec /app/docker-entrypoint.sh "$@"
fi

# The image sets VAULT_CAMERA_GATEWAY_URL to this address. Pointing it at
# another gateway, or setting it empty, leaves the bundled one stopped.
bundled_gateway_url=http://127.0.0.1:1984
camera_id=10002

gateway_pid=
app_pid=
cleanup() {
  trap - EXIT TERM INT
  if [ -n "$app_pid" ]; then kill -TERM "$app_pid" 2>/dev/null || true; fi
  if [ -n "$gateway_pid" ]; then kill -TERM "$gateway_pid" 2>/dev/null || true; fi
  wait || true
}
trap cleanup EXIT
trap 'exit 0' TERM INT

if [ "${VAULT_CAMERA_GATEWAY_URL-}" = "$bundled_gateway_url" ]; then
  if [ "$(id -u)" != 0 ]; then
    echo "PrintStash: the bundled camera gateway runs as its own user, which needs" \
      "the container to start as root; set PUID/PGID for file ownership instead," \
      "or set VAULT_CAMERA_GATEWAY_URL= to run without the gateway" >&2
    exit 64
  fi
  for name in PUID PGID; do
    if [ "${!name:-}" -eq "$camera_id" ] 2>/dev/null; then
      echo "PrintStash: $name $camera_id is reserved for the bundled camera gateway" >&2
      exit 64
    fi
  done
  # Hardware transcoding opens the render nodes handed to the container. Root's
  # group and PGID are never handed on: either can open PrintStash's files.
  gpu_groups=
  for gpu_node in "${PRINTSTASH_GPU_DEVICE_DIR:-/dev/dri}"/*; do
    [ -e "$gpu_node" ] && [ ! -d "$gpu_node" ] || continue
    group=$(stat -c %g "$gpu_node")
    if [ "$group" = 0 ] || [ "$group" -eq "${PGID:-}" ] 2>/dev/null; then continue; fi
    case ",$gpu_groups," in
      *",$group,"*) ;;
      *) gpu_groups="${gpu_groups:+$gpu_groups,}$group" ;;
    esac
  done
  if [ -n "$gpu_groups" ]; then groups=(--groups "$gpu_groups"); else groups=(--clear-groups); fi
  # Secrets such as VAULT_JWT_SECRET and storage keys stay with the API.
  (cd / && exec env -i PATH=/usr/local/bin:/usr/bin:/bin TZ="${TZ:-UTC}" \
    setpriv --reuid="$camera_id" --regid="$camera_id" "${groups[@]}" \
      --no-new-privs --inh-caps=-all --bounding-set=-all \
      /usr/local/bin/go2rtc -config /etc/printstash/go2rtc.yaml) &
  gateway_pid=$!
fi

/app/docker-entrypoint.sh /app/unified-app.sh &
app_pid=$!

# A Settings restart or any process failing must stop the entire container.
# Docker/Compose then restarts it, including migrations and every service.
status=0
wait -n $gateway_pid "$app_pid" || status=$?
exit "$status"
