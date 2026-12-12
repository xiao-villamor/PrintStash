# PrintStash Connect (beta)

Run one small Rust agent at each remote print lab. A Linux or macOS gateway
beside PrintStash communicates with the agent. With a self-hosted relay,
both sides dial out. Only the relay needs an inbound TCP port. Neither the
printer nor the PrintStash web interface needs to be public.

The agent shares only the printers in its local configuration. Each defaults
to **monitor only**. An administrator approves the lab and adds individual
printers to PrintStash. Normal printer and file permissions still apply.
Operators can upload a compatible Revision and, if enabled at the lab, start
that exact file with a separate confirmation.

This release targets Moonraker/Klipper and Bambu LAN. Test your firmware and
network with a supervised, disposable job before enabling remote starts.
Keep local supervision, a clear bed and an independent way to stop the printer.
A connection loss or revocation cannot halt a job already submitted.

## Get the binary

Use the same revision of Connect and PrintStash. Native packages include the
executable, these instructions, the dependency lockfile and service scripts.
The package workflow targets 64-bit Linux (x86 and ARM), macOS (Intel and
Apple silicon) and Windows (x86-64). Use a trusted build on your platform.
Verify the archive against its SHA-256 file. For an attested main-branch
build, also run `gh attestation verify ARCHIVE --repo xiao-villamor/PrintStash`.
Pull request artifacts are for testing only.

To build from source, install Rust 1.91, a C/C++ toolchain and CMake. In
`connect/`, run `cargo build --release --locked`. The binary is in
`target/release/`. Put it on the PATH for the commands below. The lab has
no Python or Node runtime requirement.

## 1. Set up a site beside PrintStash

Use a dedicated account. Keep private state on persistent, encrypted local
storage outside the vault data root, shared folders and source tree. Sync
the host clocks. Use an absolute private socket directory owned by the
PrintStash API account, with no symlink in the path. Run the gateway under
that same UID. The directory is a privileged local administration interface.

```sh
umask 077
export CONNECT_HOME="$HOME/printstash-workshop"
printstash-connect setup "$CONNECT_HOME" --relay relay.example.org:8443
mkdir -m 700 "$CONNECT_HOME/sockets"
export VAULT_CONNECT_DIR="$CONNECT_HOME/sockets"
```

Set `VAULT_CONNECT_DIR` in the PrintStash service environment and restart
PrintStash. Leaving it unset disables Connect. For each additional lab,
use a separate site directory, relay listener and gateway process. Share the
one socket directory across gateways. The filename before `.sock` is the
site name, with 1–64 ASCII letters, digits, underscores or hyphens.

On the relay host, copy **only** the generated `relay/` directory over an
authenticated channel, preserving private permissions. Expose one TCP port
to both networks. Run under an unprivileged account with a process supervisor.

```sh
printstash-connect relay /srv/workshop/relay 0.0.0.0:8443
```

Run the gateway on the PrintStash host under supervision.

```sh
printstash-connect serve "$CONNECT_HOME/gateway" --socket "$VAULT_CONNECT_DIR/Workshop.sock"
```

The relay uses mutually authenticated TLS 1.3 and WebSockets. Allow raw TCP
or transparent TCP pass-through. A TLS-terminating reverse proxy will break
authentication. A separate, mutually authenticated TLS 1.3 session runs
between agent and gateway. The relay can observe endpoint addresses, timing
and traffic sizes, and interrupt delivery. It has no site signing key or
application plaintext. The gateway holds the site signing key. Keep it
private and treat the gateway machine and PrintStash administrators as trusted.

**Direct route.** If the lab can reach the gateway over a private network
or VPN, use `setup DIR --direct gateway.example.org:8443` on a new site,
skip the relay, and add `--listen 10.1.0.5:8443` to `serve`. Replace the IP
with the local gateway interface. Only this mode accepts an inbound
connection on the PrintStash side.

### Optional Docker Compose gateway

For the single-container PrintStash deployment, use the matching source
checkout and a PrintStash image containing Connect support. Perform the site
setup and start the relay above. The overlay supplies the gateway and
`VAULT_CONNECT_DIR`. The API sees just the socket directory. Use the UID
and GID of the PrintStash process inside the container (default 10001).

```sh
sudo chown -R 10001:10001 "$CONNECT_HOME/gateway" "$CONNECT_HOME/sockets"
docker compose -f docker-compose.yml -f connect/compose.yaml up -d --build
```

This optional overlay builds the local [Connect image](Dockerfile).
Keep `CONNECT_HOME` set whenever using that Compose project. To run the
relay in a container, mount only its credentials read-only and publish only
its listener. The image entrypoint is `printstash-connect`.

## 2. Choose printers at the lab

Create a private `printers.json`. Replace the example addresses, serial,
access code and trusted CA path. Each printer needs a stable unique local
ID. Never point multiple agents or IDs at the same physical printer.

```json
{
  "printers": [
    {
      "id": "klipper1",
      "name": "Workshop Klipper",
      "driver": {
        "provider": "moonraker",
        "base_url": "https://klipper1.lan:7125",
        "ca_file": "/etc/printstash/klipper-ca.pem"
      }
    },
    {
      "id": "bambu1",
      "name": "Workshop Bambu",
      "driver": {
        "provider": "bambu_lan",
        "host": "192.168.10.45",
        "serial": "REPLACESERIAL",
        "access_code": "REPLACE-ME",
        "ca_file": "/etc/printstash/bambu-ca.pem"
      }
    }
  ]
}
```

- For upload only, add `"upload": true` next to `"name"`. To allow a
  separate start, set both `"upload": true` and `"start": true`. Start alone
  is invalid. No vault action can increase these local permissions.
- Prefer HTTPS for Moonraker. A custom PEM CA and `api_key` are optional.
  An API key requires HTTPS outside loopback. Plain HTTP leaves the LAN leg
  unprotected. Use it only on an isolated, trusted printer network. Restrict
  printer access to the agent host.
- For Bambu LAN, use the printer's IP and LAN access code. Default ports are
  8883 (MQTT) and 990 (implicit FTPS), plus passive data connections. The
  supplied CA must validate the server certificates. For self-signed devices
  replace `ca_file` with both `mqtt_sha256` and `ftps_sha256`, each the 64
  hex digits of the corresponding DER leaf certificate's SHA-256. Verify
  these independently at the lab. Inspect both again after firmware changes.
  Allow only trusted printer addresses through the lab firewall.
- Give the service account read access to any referenced CA files. The
  configuration and printer credentials stay at the lab. Printer names,
  IDs, provider, policy, opaque binding generation and status reach PrintStash.

On Unix, run `chmod 600 printers.json`. Check the policy with
`printstash-connect doctor --config printers.json`. This validates syntax and
policy offline. Check live communications in PrintStash after pairing.

## 3. Pair and install

In **Settings → Remote labs**, select **Create invitation**. Share it privately
with the lab operator through an authenticated channel. It contains temporary
credentials, expires in ten minutes, and authorizes one device key. Creating
a new invitation invalidates the previous one. Keep it out of command lines,
logs and support requests.

Choose one installation method. Paste the invitation at the hidden prompt,
then compare the **entire fingerprint** displayed at the lab with **Verify
fingerprint** in PrintStash over an independent channel. Only select
**Approve lab** on an exact match. If disconnected before receiving approval,
repeat pairing with the same lab directory and unexpired invitation. A
replacement device needs a new invitation.

| Platform | Install from the extracted package |
| --- | --- |
| Linux | As a dedicated user with a systemd user session, run `./packaging/unix/install.sh ./printstash-connect ./printers.json`. For unattended operation enable lingering for that account with `loginctl enable-linger USER`. Inspect with `systemctl --user status printstash-connect`. |
| macOS | Run the same Unix installer from a logged-in dedicated account. The LaunchAgent runs while that account is logged in. Use `launchctl print gui/$(id -u)/io.printstash.connect` for status. |
| Windows | From elevated 64-bit PowerShell, run `.\packaging\windows\install.ps1 -Binary .\printstash-connect.exe -Config .\printers.json`. Check `Get-Service PrintStashConnect`. The service runs as LocalService with a service-specific SID. Grant `NT SERVICE\PrintStashConnect` read access to any external CA file. |

For a foreground session or a different supervisor, run these instead.

```sh
printstash-connect pair "$HOME/lab"
printstash-connect status "$HOME/lab"
printstash-connect run "$HOME/lab" --config "$HOME/printers.json"
```

Keep the entire lab directory writable by the agent and private. The Unix
installer uses `~/.printstash-connect/lab` and the Windows installer uses
`%ProgramFiles%\PrintStash Connect\lab`. Each installs its own copy of the
configuration alongside the lab directory. Stop the service before changing
that copy, then restart it. Each changed printer requires approval again in
Remote labs. Existing records stay bound to the old configuration.

## 4. Monitor, upload and start

1. In **Remote labs**, add each approved printer. Check the lab name,
   live readings and permissions in **Printers**.
2. Send a sliced Revision to a ready printer. Select a plate when necessary.
   The lab checks the staged SHA-256, uploads without starting, and reads
   back the printer file. Bambu receives the sliced archive with plate and
   material mapping. Moonraker receives the selected G-code.
3. On the printer page, open **Files → Lab uploads**. Review the file, plate,
   target and current conditions at the lab. Explicitly confirm a start.
   The agent checks the receipt, reads back the bytes and verifies readiness
   again. Submission must begin within 15 seconds of the gateway request.
   A slow device or large file can exceed this window. Inspect the printer
   locally if a verification fails.

Only these operations are supported. There is no general LAN tunnel, shell,
camera proxy, bulk dispatch, automatic upload-and-start, or queue replay.
Use a trusted slicer and check the Revision. A checksum proves byte identity,
not the safety of G-code. Prevent concurrent writers on the printer. Firmware
may allow another client to change a file after the last readback.

## Recovery and maintenance

- **Connection loss.** The agent reconnects with randomized exponential
  backoff up to 30 seconds. Heartbeats run every 10 seconds. An interrupted
  transfer can resume from partial bytes for the same manifest before
  publication. There is one staging slot per lab, with a 4 GiB limit and
  space reserved for the journal. Abandoned files expire after an hour.
  Uploading to the printer and its verification must complete within two
  minutes. A lost publish reply may leave a file on the printer. Check
  locally before sending a new copy.
- **Unknown start.** Check the physical printer and its history, then use
  **Resolve print outcome** in PrintStash. The agent records uncertainty
  before submission and blocks subsequent starts until resolution. A lost
  reply never causes automatic resubmission. If an old binding cannot be
  reached after replacement, an administrator must retire its outcome in
  the vault. On the stopped agent, `printstash-connect reconcile DIR` lists
  unresolved printer and operation IDs. After physical verification only,
  use `reconcile DIR --printer ID --operation OP --verified` for that one
  operation. Never delete or reset the journal to clear a block.
- **Revoke.** In Remote labs, revoke the site to disconnect the device.
  Stop the old agent and run `printstash-connect unpair DIR` to remove its
  credentials. The journal is retained. Use a new invitation to pair again.
  A vault restore invalidates the previous printer bindings. Reapprove
  printers deliberately and reconcile outstanding work first.
- **Upgrade.** Stop the agent, preserve private state and the journal,
  and replace the binary and scripts with verified versions. Rerun the
  Unix installer or use `packaging/unix/uninstall.sh`. On Windows run
  `packaging\windows\uninstall.ps1` before reinstalling. Both uninstallers
  keep credentials and receipts. Revoke and unpair before decommissioning.
- **Certificates.** Online devices renew 30-day certificates with less than
  15 days remaining. After expiry revoke and re-pair. Before the annual
  gateway and relay certificate expiry, stop the gateway, run
  `printstash-connect rotate OLD/gateway NEW`, deploy only `NEW/relay` at
  the relay and restart with `NEW/gateway`. Retire the old server keys.
  The original five-year site CA stays in use. Provision a fresh site
  before its expiry or if a server key or the CA may have been compromised.
  Keep separate protected backups of gateway state. Restoring stale grants
  could restore access to a previously revoked key.

## Verification

Run the following from the source checkout's `connect/` directory on Linux
or macOS. The last test needs PrintStash's full backend environment.

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
python3 tests/service.py
../backend/.venv/bin/python tests/stack.py
```

For a one-off connectivity diagnostic, `init TEMP` generates 24-hour test
credentials. Start `relay TEMP/relay 127.0.0.1:8443`, then run
`gateway TEMP/gateway 127.0.0.1:8443` and `agent TEMP/agent 127.0.0.1:8443`
concurrently. Both report a successful encrypted round trip. Diagnostic
credentials cannot enroll lab printers.
