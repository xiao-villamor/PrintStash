#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 <directory>" >&2
  exit 2
fi
destination="$1"
dockerfile="$(dirname -- "${BASH_SOURCE[0]}")/../backend/Dockerfile"

pinned() {
  local value
  value="$(sed -n "s/^ARG $1=\([^[:space:]]\{1,\}\)\$/\1/p" "$dockerfile")"
  if [[ -z "$value" ]]; then
    echo "backend/Dockerfile does not pin $1" >&2
    return 1
  fi
  printf '%s' "$value"
}

platform="$(uname -s)-$(uname -m)"
case "$platform" in
  Linux-x86_64) machine=x86_64 architecture=AMD64 ;;
  Linux-aarch64 | Linux-arm64) machine=aarch64 architecture=ARM64 ;;
  *) echo "Rustic has no pinned release for $platform" >&2; exit 1 ;;
esac
version="$(pinned RUSTIC_VERSION)"
digest="$(pinned "RUSTIC_${architecture}_SHA256")"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
curl --fail --silent --show-error --location \
  --retry 5 --retry-all-errors --connect-timeout 15 --max-time 180 \
  --output "$work/rustic.tar.gz" \
  "https://github.com/rustic-rs/rustic/releases/download/v${version}/rustic-v${version}-${machine}-unknown-linux-musl.tar.gz"
if ! printf '%s  %s\n' "$digest" "$work/rustic.tar.gz" | sha256sum --check --status; then
  echo "The Rustic $version download does not match its pinned digest" >&2
  exit 1
fi
tar -xzf "$work/rustic.tar.gz" -C "$work" --no-same-owner rustic
install -D -m 0755 "$work/rustic" "$destination/rustic"
"$destination/rustic" --version
if [[ -n "${GITHUB_PATH:-}" ]]; then
  realpath -- "$destination" >> "$GITHUB_PATH"
fi
