#!/bin/sh
# Stop the user service, retaining keys, local policy and the receipt journal.
set -eu
case "$(uname -s)" in
    Linux)
        systemctl --user disable --now printstash-connect.service
        rm -f "$HOME/.config/systemd/user/printstash-connect.service"
        systemctl --user daemon-reload
        ;;
    Darwin)
        service="gui/$(id -u)/io.printstash.connect"
        if launchctl print "$service" >/dev/null 2>&1; then
            launchctl bootout "$service"
        fi
        rm -f "$HOME/Library/LaunchAgents/io.printstash.connect.plist"
        ;;
    *) exit 1 ;;
esac
rm -f "$HOME/.printstash-connect/printstash-connect"
