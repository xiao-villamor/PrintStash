# Optional OrcaSlicer desktop companion

Run PrintStash on the server and use the operator's installed OrcaSlicer on a Linux desktop. The operator starts the companion in the foreground and can stop it with Ctrl+C. The desktop accepts one slice at a time through a private Unix socket. It opens no TCP listener, starts no desktop session and has no print command.

The server can request the approved catalog, validate a plate and slice a model while the companion is connected. Anyone who can reach the socket can use those operations. Use a server you trust. Model geometry and slicing settings travel to the desktop. G-code and estimates travel back. The companion needs no PrintStash account, API token, cloud account or printer address.

## Prepare the desktop

Use the Linux requirements, operator-reviewed profiles and pinned OrcaSlicer 2.5.3 installation in the [engine guide](../orca-engine/README.md). The desktop user needs working Bubblewrap isolation and Python 3.11 or later at `/usr/bin/python3`. Install OrcaSlicer separately. The companion ships no executable or profiles from OrcaSlicer.

Keep the two directories `orca-engine` and `orca-companion` next to each other. These commands start in the PrintStash checkout. Use absolute paths and a private directory on a filesystem that supports Unix sockets.

```sh
engine="$PWD/integrations/orca-engine"
companion="$PWD/integrations/orca-companion/printstash-orca-companion"
config="$HOME/.config/printstash/orca.json"
desktop="$HOME/.local/run/printstash"
install -d -m 0700 "$desktop"
chmod 0600 "$config"
"$engine/printstash-orca" --config "$config" catalog
```

Resolve catalog or sandbox errors before connecting. Keep the config, presets, adapter and installation outside PrintStash storage. The companion rejects root, shared socket directories, symlinked configuration paths and configuration files writable by other users. Socket names can contain ASCII letters, digits, dots, dashes, underscores and slashes, with at most 107 bytes including the directory.

## On the same machine

When PrintStash and the desktop use the same local account, run the companion directly.

```sh
"$companion" --config "$config" --socket "$desktop/desktop.sock"
```

Use that absolute socket path in the client configuration below. The listener checks the local peer's kernel UID and passes each accepted connection to the existing isolated engine service.

## On separate machines

The desktop starts an outbound OpenSSH session to the PrintStash host. The server needs an existing SSH service that permits reverse Unix socket forwarding. Have its administrator provision a dedicated, unprivileged account and key, and a private directory writable by that account. The PrintStash API and worker must be able to connect as the socket owner. With a container, match the mapped host UID and mount the socket directory read-only into both processes.

Restrict the account to a dedicated desktop key, for example with the `restrict,port-forwarding` authorized-key options. A minimal server policy for an account called `printstash` follows. Review it with the server administrator. The companion makes no changes to SSH configuration.

```text
Match User printstash
    AuthenticationMethods publickey
    MaxSessions 0
    AllowAgentForwarding no
    X11Forwarding no
    PermitTunnel no
    PermitTTY no
    AllowStreamLocalForwarding remote
    AllowTcpForwarding remote
    PermitListen none
    StreamLocalBindMask 0177
    StreamLocalBindUnlink no
```

On Debian's OpenSSH 10, reverse stream forwarding also uses the remote forwarding permission. Keep `PermitListen none` together with it to prohibit TCP forwarding listeners. `MaxSessions 0` blocks shells, subsystems and commands. An account with Unix forwarding permission can create sockets wherever it can write. Restrict its filesystem permissions accordingly.

Verify the server's host key with the operator and store it in the desktop user's known-hosts file before connecting. The companion reads no SSH client configuration and never adds new host keys. It accepts public-key authentication only. Load a passphrase-protected identity into the **local** SSH agent in advance. Agent forwarding is disabled.

```sh
"$companion" --config "$config" --socket "$desktop/desktop.sock" \
  --ssh printstash@nas --port 22 \
  --identity "$HOME/.ssh/printstash" \
  --known-hosts "$HOME/.ssh/known_hosts" \
  --remote-socket /home/printstash/.local/run/printstash/desktop.sock
```

Use `user@hostname` or `user@IPv4`. The identity and known-hosts arguments are optional for default OpenSSH paths. The startup line confirms that the desktop is listening. Verify the tunnel from the server with the catalog check below.

## Configure the PrintStash host

Create a protected file such as `/home/printstash/.config/printstash/desktop.json` with exactly one key. The socket path must be visible to the client inside its runtime.

```json
{"socket":"/home/printstash/.local/run/printstash/desktop.sock"}
```

From the server checkout, test as the PrintStash service account in a writable directory.

```sh
client="$PWD/integrations/orca-engine/printstash-orca-client"
endpoint=/home/printstash/.config/printstash/desktop.json
"$client" --config "$endpoint" catalog
```

Use the absolute paths to that client and JSON file as the runner and configuration of the [desktop provider](../../docs/slicers.md#configure-slicing-engines). For a single engine, set `VAULT_SLICING_RUNNER` and `VAULT_SLICING_CONFIG` to those paths for the API and worker, then restart those processes. Keep OrcaSlicer, its libraries and all profile bundles on the desktop.

## Disconnect and reconnect

Stopping the desktop interrupts active work, reaps its child processes and removes its private staging directory and original local socket. The companion refuses to replace an existing path. If the SSH connection drops, the companion exits. A disconnected engine cannot slice. Other PrintStash functionality stays available.

OpenSSH may leave an inactive socket name on the server after disconnecting. The companion has no remote shell to remove it. Before reconnecting, the server operator can verify the exact dedicated pathname with `ss -xlpn` and remove **only** the stale socket they own after confirming that no process listens there. A fresh socket path and an updated client JSON also work. Leave `StreamLocalBindUnlink` disabled to protect existing files. To disable the provider, stop the companion and remove that provider's configuration.

## Verify a development setup

The focused tests need pytest and OpenSSH. Run them from this directory as a non-root account.

```sh
python3 -m pytest -q tests/test_companion.py
```

The opt-in smoke test uses the installed engine, the repository's 3DBenchy, a temporary loopback-only SSH daemon and one-use SSH keys. It checks generated G-code, cancellation and rejection of an unknown host. It never contacts a printer. Set `TMPDIR` to a short private path with enough space for the desktop staging files.

```sh
PRINTSTASH_ORCA_TEST_CONFIG="$config" PYTHONPATH=../orca-engine \
  python3 -m pytest -q smoke/desktop.py
```
