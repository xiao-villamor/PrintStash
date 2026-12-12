# PrintStash Connect probe

Test whether a gateway and a remote lab can each dial the same relay and
complete an authenticated round trip. This is a standalone diagnostic for
one pair. It has no access to the PrintStash API, printers or files in the
Vault. The default PrintStash installation is unchanged.

Use a controlled test network. This prototype has no online enrollment,
per-device revocation, automatic renewal or persistent agent service.
A successful probe establishes connectivity for this exchange only.

## Run locally

Build with Rust 1.91 and a native C toolchain for AWS-LC. Run these commands
from the repository root on Linux or macOS. The example uses a private
temporary directory. The credential directory passed to `init` must be new.

```sh
cd connect
cargo build --release --locked
bin=./target/release/printstash-connect
work=$(mktemp -d)
"$bin" init "$work/site"
"$bin" relay "$work/site/relay" 127.0.0.1:8443 &
relay_pid=$!
```

Wait for `listening 127.0.0.1:8443`. In the same shell run both endpoints.

```sh
"$bin" gateway "$work/site/gateway" 127.0.0.1:8443 &
gateway_pid=$!
"$bin" agent "$work/site/agent" 127.0.0.1:8443
wait "$gateway_pid"
kill "$relay_pid"
```

Expect `authenticated round trip complete` from **both** endpoints and zero
exit codes. Remove the temporary directory and all credential copies when
finished. The relay can serve another probe until stopped.

## Test across networks

1. On a trusted offline machine, generate one set of credentials with
   `init`. It creates an ephemeral site issuer and three role directories.
   The issuer's private key stays in memory. Role certificates expire
   after 24 hours. Keep clocks synchronized.
2. Transfer only the matching directory to each machine over a confidential,
   authenticated channel. Each contains one private key and public certificates.
   Restrict the directory to the service account. Unix creation modes are
   0700 for directories and 0600 for keys. On Windows use a private parent
   directory with a restricted ACL. Never copy the entire site to the relay.
3. Run `printstash-connect relay PATH_TO_RELAY_DIR LISTEN_IP:8443` on a host
   reachable from both networks. Restrict its firewall to the two sites.
   Use unprivileged accounts. Only the relay listens. Both sites can be behind NAT.
4. Within 20 seconds of each other, run
   `printstash-connect gateway PATH_TO_GATEWAY_DIR RELAY_HOST:8443` at
   the vault and `printstash-connect agent PATH_TO_AGENT_DIR RELAY_HOST:8443`
   at the lab. Use the same port at both ends.

The host and port select the network destination. The private site CA and
fixed TLS names authenticate the roles. The probe requires direct TCP or
transparent TCP pass-through. A proxy that terminates TLS cannot preserve
the relay's mutual authentication.

## What the exchange proves

Each endpoint uses TLS 1.3 client authentication before the relay upgrades
the connection to WebSocket. The relay identifies clients by their verified
leaf certificates. It waits for one agent and one gateway, rejecting duplicates.
Inside those WebSockets the agent starts a second mutual TLS 1.3 session
with the gateway. The gateway issues a fresh 32-byte challenge, checks the
response and sends a receipt. The relay can observe peers, sizes and timing
and can interrupt delivery. It receives no endpoint private keys or plaintext
probe messages.

The relay permits 16 concurrent handshakes with a five-second limit per
handshake. It allows 32 KiB per binary message and 128 KiB total over ten
seconds per paired exchange. Each endpoint exits after a single attempt with
a 30-second deadline. Check connectivity, clock skew and role directories
on failure. After an interrupted attempt, let the waiting slot expire or
restart the relay before retrying both endpoints. To replace a lost key,
stop all three processes and provision a fresh site on all hosts.

## Verify from the connect directory

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```
