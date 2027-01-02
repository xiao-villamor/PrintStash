# Optional OrcaSlicer engine

PrintStash can slice a plate using a local installation of OrcaSlicer 2.5.3. You supply the executable, its libraries and reviewed profiles. The adapter ships no OrcaSlicer files. Slicing is optional. See the [editor guide](../../docs/slicers.md#configure-slicing-engines) for multiple installations, the desktop companion and the separate browser engine.

Choose a non-root Linux host with unprivileged user namespaces. A native PrintStash installation can call the runner directly. For Docker, a small client sends one request over a Unix socket to the same host runner. The stock container lacks Bubblewrap and may prohibit nested namespaces. Mounting the executable alone is insufficient. Keep the container's existing security controls and leave the Docker socket inaccessible.

Back up the library before upgrading PrintStash. You can turn slicing off and continue to review saved results. Downgrading to a release before web slicing would lose slice history and the safeguards on experimental Revisions. If the database contains slicing data, the migration stops and asks you to use your pre-upgrade backup.

## 1. Prepare the host

The tested host is Debian 13 on x86-64 with Python 3.13, Bubblewrap 0.12 and a readable `/proc`. Python 3.11 or newer must be available at `/usr/bin/python3`. The adapter uses only its standard library. The OrcaSlicer executable links desktop libraries even in headless mode. It needs no display server or desktop session.

Run these commands from the PrintStash source root. The installation paths below should be new directories owned by the operator. Run the package and file installation steps as an administrator. The runner itself refuses to launch OrcaSlicer as root.

```sh
sudo apt-get install --no-install-recommends python3 bubblewrap libopengl0 \
  libgl1 libegl1 libwebkit2gtk-4.1-0 libgstreamer-plugins-base1.0-0 \
  libsecret-1-0 libsm6 libwayland-egl1

adapter=integrations/orca-engine
sudo install -d -m 0755 /opt/printstash-orca/orca_engine
sudo install -m 0755 "$adapter"/printstash-orca "$adapter"/printstash-orca-service /opt/printstash-orca/
sudo install -m 0644 "$adapter"/orca_engine/*.py /opt/printstash-orca/orca_engine/
```

For the socket deployment, create a dedicated host user. For native execution, set `runner_user` and `runner_group` to the existing non-root account and group running PrintStash instead.

```sh
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin printstash-orca
runner_user=printstash-orca
runner_group=printstash-orca
```

Obtain and verify the [OrcaSlicer 2.5.3 release](https://github.com/OrcaSlicer/OrcaSlicer/releases/tag/v2.5.3) yourself. Use its Linux x86-64 AppImage and the matching source archive for native **preset data**. Extract the trusted AppImage in a new directory as an ordinary user. Set `ORCA_APPIMAGE` to its absolute path.

```sh
mkdir orca-unpack
(cd orca-unpack && "$ORCA_APPIMAGE" --appimage-extract)
sudo install -d -m 0755 /opt/orcaslicer/2.5.3
sudo cp -R orca-unpack/squashfs-root/. /opt/orcaslicer/2.5.3/
sudo chmod -R u+rwX,go+rX,go-w /opt/orcaslicer/2.5.3
sha256sum /opt/orcaslicer/2.5.3/bin/orca-slicer
```

Keep the full extracted directory and library layout. Protect it against writes by the service account. Record the SHA-256 of `bin/orca-slicer`, which differs from the outer AppImage digest.

## 2. Prepare and review a profile

A bundle is a compatible machine, nozzle, filament and process. Create one directory per approved combination. The offline `bundle` command reads local JSON files in `machine/`, `filament/` and `process/` under one vendor's directory. It does not fetch files, change PrintStash settings, approve a profile or start the engine.

For a reproducible example, set `ORCA_VENDOR` to the extracted source tree's `resources/profiles/BBL` directory. The compiled `.opc` files inside the AppImage cannot substitute for these JSON files.

```sh
runner=/opt/printstash-orca/printstash-orca
"$runner" bundle "$ORCA_VENDOR" "$PWD/x1c-standard" \
  --machine "Bambu Lab X1 Carbon 0.4 nozzle" \
  --filament "Bambu PLA Basic @BBL X1C" \
  --process "0.20mm Standard @BBL X1C" \
  --brim-type auto_brim --surface "Cool Plate"
```

The stock process in this example omits the editor's brim mode, so the operator sets it explicitly. Use `--surface "Textured PEI Plate"` for a compatible textured-plate profile. A filament with a zero temperature for the selected surface is rejected.

Review the generated JSON, especially machine and filament start/end G-code, macros, temperatures, plate limits, extrusion offsets and material pairing. Only use sources you trust. Profiles cannot come from an API request, model metadata or a browser upload. Keep connection credentials, post-processing, project inheritance, plugins and external file references out of the bundle. An executable digest or successful slice cannot establish that a printer macro is safe for your machine.

The same format supports manually prepared native profiles. Store `machine.json`, `filament.json` and `process.json` at the bundle root. For a profile that declares `inherits`, put its immediate parent in `parents/process-1.json`, its next parent in `parents/process-2.json` and so on, using the appropriate kind. Each file's `name` and `type` must match. Chains include at most twelve levels. The bundle command materializes standalone local templates before writing these files. Leaf values override template and parent values. No further includes are followed during a job.

After reviewing any changes, fingerprint the bundle and install a protected copy.

```sh
"$runner" fingerprint "$PWD/x1c-standard"
sudo install -d -m 0750 -o root -g "$runner_group" /etc/printstash-orca/profiles
sudo cp -R x1c-standard /etc/printstash-orca/profiles/
sudo chown -R "root:$runner_group" /etc/printstash-orca/profiles/x1c-standard
sudo chmod -R u+rwX,g+rX,g-w,o-rwx /etc/printstash-orca/profiles/x1c-standard
```

## 3. Pin the installation

Create `/etc/printstash-orca/config.json` as a root-owned file readable by `runner_group`, mode `0640`. Replace the two placeholder strings with the 64 lowercase hexadecimal digits from the previous steps.

```json
{
  "app": "/opt/orcaslicer/2.5.3",
  "binary_sha256": "<executable SHA-256>",
  "profiles": {
    "x1c-standard": {
      "directory": "/etc/printstash-orca/profiles/x1c-standard",
      "sha256": "<bundle SHA-256>"
    }
  }
}
```

An optional top-level `libraries` path may point to a dedicated directory of trusted runtime libraries for this build. The engine can read that entire directory, so keep unrelated data out of it. System libraries come from the Debian x86-64 library directory. Every path in the configuration must be absolute. Keep configuration, presets, executable and libraries outside the application data directory and inaccessible for writes by PrintStash.

Check discovery as the actual host user.

```sh
sudo -u "$runner_user" "$runner" --config /etc/printstash-orca/config.json catalog
```

This verifies the binary digest, invokes its isolated version probe and returns approved profiles with their exact hashes and defaults. Missing dependencies, blocked namespaces and changed digests fail closed. To upgrade a profile, create a new bundle, review it and replace its entry. Queued requests retain the exact approved identity and fail on drift.

## 4. Connect PrintStash

### Native installation

Set these variables for the API and every process that may run slicing jobs. Restart those processes.

```sh
VAULT_SLICING_RUNNER=/opt/printstash-orca/printstash-orca
VAULT_SLICING_CONFIG=/etc/printstash-orca/config.json
```

### Container installation

The [socket](systemd/printstash-orca.socket) accepts only a local Unix stream. Its [service](systemd/printstash-orca@.service) handles one connection, checks the kernel-reported peer UID, and invokes the fixed host runner. No TCP listener, shared database, PrintStash storage mount on the host service or persistent worker is required.

The units assume the application runs as UID `10001` on the host. For a custom PUID, user namespace remapping or rootless Docker, use the actual host-mapped UID in **both** `SocketUser=` and `--uid`. Install the units after checking those values.

```sh
sudo install -m 0644 "$adapter"/systemd/printstash-orca.socket \
  "$adapter"/systemd/printstash-orca@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now printstash-orca.socket
```

From a PrintStash checkout, add the matching override to your usual Compose command. The first command uses the standard installation. The second applies to advanced Compose. Keep the same project name, profiles, data mounts and version you normally use.

```sh
docker compose -f docker-compose.yml -f integrations/orca-engine/compose.yml up -d
docker compose -f docker-compose.advanced.yml -f integrations/orca-engine/compose.advanced.yml up -d
```

For custom installations, mount the socket **directory** and the adapter read-only in the unified container, or in both the API and worker. The overrides supply the following settings.

```yaml
environment:
  VAULT_SLICING_RUNNER: /opt/printstash-orca/printstash-orca-client
  VAULT_SLICING_CONFIG: /opt/printstash-orca/socket.json
volumes:
  - ./integrations/orca-engine:/opt/printstash-orca:ro
  - /run/printstash-orca:/run/printstash-orca:ro
```

Keep the client directory in a protected installation path if you deploy without a source checkout. It needs `printstash-orca-client`, `socket.json` and `orca_engine/`. The paths in the host configuration stay on the host. The request protocol carries a fixed operation, bounded JSON and STL bytes. The response carries a bounded receipt and, on success, the settings snapshot and G-code. No caller path or executable is accepted. A disconnected client stops an active slice and the host removes its private staging directory.

Recreate the affected containers with those settings. To disable slicing, unset both variables, remove the optional mounts and restart the affected services. On a socket host, disable new connections with `sudo systemctl disable --now printstash-orca.socket`.

## 5. Verify the first result

Open a small single-material STL in PrintStash, confirm its dimensions in millimetres, choose an approved profile and compare Prepare with Preview. Review the real toolpath, settings and estimates. Slicing never connects to a printer or authorizes printing.

Developers with a prepared backend test environment can run the optional native contracts from `integrations/orca-engine/`. Point `TMPDIR` at a private scratch directory on disk. The native test checks the repository's 3DBenchy against each configured bundle. Run the advanced tests with an approved multicolor X1 Carbon profile. The container test also needs a locally available PrintStash image, a non-root host user, Docker with ordinary UID mapping, and a short scratch path for Unix socket names. It creates a temporary network-disabled client and an unprivileged host process, without installing units.

```sh
export PRINTSTASH_ORCA_TEST_CONFIG=/etc/printstash-orca/config.json
../../backend/.venv/bin/python -m pytest -q smoke/native.py
../../backend/.venv/bin/python -m pytest -q smoke/advanced.py
export PRINTSTASH_ORCA_TEST_IMAGE=your-local-printstash-image
../../backend/.venv/bin/python -m pytest -q smoke/bridge.py
```

## Limits and failure handling

- This runner accepts one rectangular plate with up to 16 objects, binary or ASCII STL in millimetres, at most 50 MiB per file, 100,000,084 source bytes total and two million triangles after duplication. It stages fresh binary meshes in their requested poses. Automatic orientation and arrangement in the native executable are disabled. Keep at least 2 mm between object bounds with room for brims and skirts. Exclusion volumes reserve their full XY footprints.
- The API opens STEP and 3MF files in a bounded geometry worker and verifies the reviewed part digests again at execution. The adapter receives only the checked STL parts and structured selections. For object overrides, painted faces, modifiers or multiple slots it builds a fresh, restricted project. It never gives an uploaded project to the native executable.
- Use one 0.4 or 0.6 mm nozzle, 1.75 mm PLA or PETG, a compatible Cool Plate or Textured PEI Plate, and a by-layer process. Process and filament must explicitly list the machine. The catalog advertises the supported controls and ranges for each preset. Keep all machine scripts under operator control.
- On supported X1 Carbon profiles, choose up to four slots of the same material. Each must match the approved printer, nozzle, process, surface and compatible thermal settings. The adapter verifies the installed change-filament template and the resulting tool changes. Set a support or interface filament only with supports enabled. The adapter rejects mixed PLA and PETG setups.
- The non-root sandbox has no host network, desktop or printer devices. Application and input mounts are read-only. Work, temporary files, shared memory and output have separate limits of 64, 16, 8 and 288 MiB. A slice is limited to two CPUs, 90 CPU seconds, 90 seconds of engine time, 2 GiB of process address space, 128 processes per user and 256 MiB per file. The adapter has a 120-second deadline. One exclusive lock per installed executable bounds concurrent slices. The socket host also caps concurrent connections at four, each with a 140-second deadline and a 3 GiB service memory limit.
- Each completed run must report a clean exit and strict result with no warnings, the expected objects and filament assignments, consistent layer and per-slot material statistics, matching effective settings, a supported command vocabulary and a complete G-code footer. The receipt includes a SHA-256 of the entire file. Settings capture the machine, filament, applied process, inherited profile digests and actual exported configuration. A successful check is not a physical safety certification.
- Review the machine startup script before approving its digest. The runner matches startup motion against the pinned profile in order. Only that sequence can authorize a stationary purge off the bed or calibration along an exclusion boundary or above a shallow obstruction. Deposits must stay on the bed and clear of obstruction interiors. The runner compares moving extrusion, including calibration, with the reported filament length and volume. Ordinary stationary extrusion must recover a prior retraction. Unsupported template expansions or inconsistent motion fail validation.
- A tapered tip can end in a layer with only travel and a verified tool change. The adapter checks the height markers against the statistics and profile, rejects any deposition on that layer, and returns `travel_only_last_layer` for review. The preview slider counts layers with deposited material. The result retains the engine’s layer count. If the G-code footer disagrees with that count, `layer_mismatch` blocks publication. Reorient the model or try a finer profile before slicing again.
- `invalid_source` indicates a damaged, changed or unsupported mesh. `invalid_plate` indicates placement, dimensions, spacing or object limits. For `unsupported_color`, keep the original file and use an editable 3MF or a plain STL without embedded colors, materials or per-facet attributes. For `needs_support`, reorient the object or enable supports and slice again. `incompatible` covers profile drift and unsupported combinations. For `unavailable`, check the pinned installation, namespace access, optional socket permissions and whether another slice is active. For `timeout`, reduce plate complexity. For `failed`, inspect the mesh and approved profiles. No partial result is published.
