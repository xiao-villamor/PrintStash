#!/bin/sh
# Install as the dedicated lab account. No system files or login shell changes.
set -eu
umask 077
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ] || { [ "${3:-}" != "" ] && [ "${3:-}" != "--prepare-only" ]; }; then
    echo "Usage: install.sh BINARY PRINTERS_JSON [--prepare-only]" >&2
    exit 2
fi
root="$HOME/.printstash-connect"
binary="$root/printstash-connect"
config="$root/printers.json"
lab="$root/lab"
case "$HOME" in
    *[!A-Za-z0-9_./-]*|'') echo "Use a dedicated account with a simple home path" >&2; exit 1 ;;
esac
[ ! -L "$root" ] || exit 1
mkdir -p "$root"
chmod 700 "$root"
"$1" doctor --config "$2"
# Rename within the private directory so a running binary can be upgraded.
install -m 700 "$1" "$binary.new"
install -m 600 "$2" "$config.new"
mv -f "$binary.new" "$binary"
mv -f "$config.new" "$config"
if [ ! -f "$lab/device.json" ]; then
    "$binary" prepare "$lab"
    if [ "${3:-}" != "--prepare-only" ]; then "$binary" pair "$lab"; fi
fi
case "$(uname -s)" in
    Linux)
        unit_dir="$HOME/.config/systemd/user"
        mkdir -p "$unit_dir"
        unit="$unit_dir/printstash-connect.service"
        cat > "$unit" <<UNIT
[Unit]
Description=PrintStash Connect lab
After=network.target

[Service]
Type=exec
ExecStart=$binary run $lab --config $config
UMask=0077
NoNewPrivileges=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictSUIDSGID=yes
LockPersonality=yes
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
UNIT
        if [ "${3:-}" != "--prepare-only" ]; then
            systemctl --user daemon-reload
            systemctl --user enable printstash-connect.service
            systemctl --user restart printstash-connect.service
        fi
        ;;
    Darwin)
        plist_dir="$HOME/Library/LaunchAgents"
        mkdir -p "$plist_dir"
        plist="$plist_dir/io.printstash.connect.plist"
        cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>io.printstash.connect</string>
  <key>ProgramArguments</key>
  <array>
    <string>$binary</string><string>run</string><string>$lab</string>
    <string>--config</string><string>$config</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>Umask</key><integer>63</integer>
</dict>
</plist>
PLIST
        plutil -lint "$plist"
        if [ "${3:-}" != "--prepare-only" ]; then
            domain="gui/$(id -u)"
            if launchctl print "$domain/io.printstash.connect" >/dev/null 2>&1; then
                launchctl bootout "$domain/io.printstash.connect"
            fi
            launchctl bootstrap "$domain" "$plist"
        fi
        ;;
    *) echo "Unsupported service manager" >&2; exit 1 ;;
esac
