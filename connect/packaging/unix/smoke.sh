#!/bin/sh
# Check the actual package in an empty account without replacing the runner's services.
set -eu
umask 077
HOME="$(mktemp -d /tmp/ps-connect.XXXXXXXX)"
export HOME
trap 'rm -rf "$HOME"' EXIT
policy="$HOME/printers.json"
printf '%s\n' '{"printers":[]}' >"$policy"
root="$HOME/.printstash-connect"
for attempt in 1 2; do
    "$(dirname "$0")/install.sh" "$1" "$policy" --prepare-only
    cmp "$1" "$root/printstash-connect"
    cmp "$policy" "$root/printers.json"
    test -s "$root/lab/receipts.db"
done
case "$(uname -s)" in
    Linux) systemd-analyze verify "$HOME/.config/systemd/user/printstash-connect.service" ;;
    Darwin) plutil -lint "$HOME/Library/LaunchAgents/io.printstash.connect.plist" ;;
esac
