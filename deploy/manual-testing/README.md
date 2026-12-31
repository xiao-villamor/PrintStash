# PrintStash pre-release manual-test stack

This is a disposable, isolated Compose project for release validation. It
builds the current checkout and runs PrintStash with PostgreSQL and S3
(SeaweedFS), plus Spoolman 0.26.0. Authentik 2026.5.5 and the printer
emulators are opt-in profiles. No service uses host networking, the Docker
socket, or a Redis dependency.

Do not use this harness for production or real credentials. The checked-in
defaults are deliberately public test values. Published ports bind to
`127.0.0.1`; use a separate copied env file if multiple people share a host.
The canonical env filename in every command below is
`deploy/manual-testing/.env`.

## Prerequisites and environment

Run commands from the repository root. Docker Compose v2, `curl`, `jq`, and a
POSIX shell are required on the host. Copy the test-only values once:

```sh
cp deploy/manual-testing/.env.example deploy/manual-testing/.env
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env config
```

The config command only renders YAML; it does not pull or start images. Keep
the copied `.env` local. `PRINTSTASH_IMAGE_TAG=candidate` makes locally built
API/frontend images addressable as `printstash-manual-api:candidate` and
`printstash-manual-frontend:candidate`.

## Two supported database modes

Both modes use S3 for model/file objects. The default mode is PostgreSQL and
is the realistic deployment topology. The integrated PrintStash backup/restore
flow supports both PostgreSQL and file-backed SQLite: PostgreSQL is captured as
a portable SQLite-format snapshot inside the PrintStash archive and restored
through the same API. The external `pg_dump`/`pg_restore` procedure below remains
available for operator-managed pre-upgrade snapshots; it is not required by the
integrated flow.

These modes pin database and storage settings into the application runtime
configuration. Never switch PostgreSQL+S3, SQLite+S3, or SQLite+local on
retained configured volumes: changing `VAULT_DB_URL` or the storage backend is
not a migration. Export the paired database/object evidence first, then reset
before changing mode (or use a separately copied checkout/project):

```sh
# First follow the integrated PostgreSQL+S3 or SQLite+S3 backup below.
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env down -v --remove-orphans
```

### Default: PostgreSQL + S3 + Authentik

The copied env file already selects PostgreSQL and OIDC. Start the core stack
with the `identity` profile, then prove the application and OIDC provider are
actually ready (Compose health alone does not prove blueprint reconciliation):

```sh
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env --profile identity \
  up --wait --build
./deploy/manual-testing/bin/wait-ready.sh deploy/manual-testing/.env
```

### SQLite + S3 without identity

Use shell overrides for a clean one-command mode switch; they take precedence
over values in `.env`. Do not include `--profile identity` in this mode:

```sh
VAULT_DB_URL=sqlite:////data/db/printstash.sqlite \
VAULT_OIDC_ENABLED=false \
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env \
  up --wait --build
VAULT_OIDC_ENABLED=false ./deploy/manual-testing/bin/wait-ready.sh \
  deploy/manual-testing/.env
```

The PostgreSQL container may remain present because it is part of this single
Compose project, but the API does not connect to it in SQLite mode. Keep the
same mode for a backup/restore test: changing `VAULT_DB_URL` against retained
data is not a migration.

### SQLite + local storage for external-library write-back

External-library indexing works against S3, but PrintStash's deliberate
write-back guard requires the vault storage backend to be local. Use this
separate disposable mode when testing an upload/revision written back into the
mounted library (it is not the PostgreSQL+S3 or SQLite+S3 backup mode):

```sh
VAULT_DB_URL=sqlite:////data/db/printstash.sqlite \
VAULT_STORAGE_BACKEND=local \
VAULT_OIDC_ENABLED=false \
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env \
  up --wait --build
VAULT_OIDC_ENABLED=false ./deploy/manual-testing/bin/wait-ready.sh \
  deploy/manual-testing/.env
```

For first-run setup in this mode, send the same setup request below with
`storage_backend` set to `local` (the S3 fields may be omitted). Then enable
the external-library feature, create `/manual-external`, ingest a model with
that library as its target, and verify the new file is created below the host
fixture directory. Repeat with the same filename to exercise the collision
safe suffix, then read the host directory back before deleting the fixture. In
the web import dialog, select the external library as the target; that is the
write-back operation covered by this mode.

### Optional printer emulators

Add the `emulators` profile to either mode. They are built from the checked-in
core testkit, so no package installation occurs at container startup:

```sh
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env --profile identity --profile emulators \
  up --wait --build
```

For the SQLite/no-identity mode, omit `--profile identity` and add only
`--profile emulators`.

#### Watch an emulated print through its camera

Open `http://127.0.0.1:7125` for the Klipper emulator's bed. Load a G-code
there, drop one on the picture, or send one from PrintStash. The page also
moves the progress, turns the camera and shows failures such as spaghetti, a
detached part or a camera that is offline.

In PrintStash, add the printer as Klipper (Moonraker) with
`http://mock-moonraker:7125`. Then add a camera of the type Moonraker webcam
and choose Emulated camera. Every picture is marked as simulated.

Tests can use the same API: `PUT /gcode?name=part.gcode&start=true` with the
file as the body, `POST /control` with `{"progress": 0.5, "fault": "spaghetti"}`, and
`GET /state`. Set `MOCK_PRINT_SECONDS` in the env file for a slower print.

#### Replay native printer telemetry

All five native monitors start with a print in progress and hold each reading
until you change it. In the full stack use the following internal addresses.
The exposed host ports are bound to loopback.

| Integration | Address for the PrintStash container | Emulator credentials |
| --- | --- | --- |
| Flashforge | `http://mock-flashforge:8898` | Serial `TEST-5M` and check code `test-code` |
| Creality LAN | `ws://mock-creality:9999` | None |
| Duet 3 SBC | `http://mock-duet:8080` | Leave the password blank |
| UltiMaker | `http://mock-ultimaker:8080` | None |
| Raise3D | `http://mock-raise3d:10800` | Password `test-password` |

To run the five emulators separately, use a fresh project and unused loopback
ports. The following example overrides the host ports in the copied env file
for this shell only.

```sh
export FLASHFORGE_PORT=28898 CREALITY_PORT=29999 DUET_PORT=28081
export ULTIMAKER_PORT=28082 RAISE3D_PORT=30800
native_lab() {
  docker compose -p "printstash-native-$$" -f deploy/manual-testing/compose.yml \
    --env-file deploy/manual-testing/.env --profile emulators "$@"
}
native_lab up --build --wait --no-deps mock-flashforge mock-creality mock-duet mock-ultimaker mock-raise3d
for port in "$FLASHFORGE_PORT" "$CREALITY_PORT" "$DUET_PORT" "$ULTIMAKER_PORT" "$RAISE3D_PORT"; do
  curl -fsS "http://127.0.0.1:$port/health" | jq
done
```

Connect a host client to the loopback ports above. Creality streams status at
`ws://127.0.0.1:29999/`. Its HTTP control advances the `finish` trace one frame
per POST. From frame 0, five advances reach completion, the sixth reaches
standby and the seventh ends the trace. Further advances return
`{"advanced":false}`. Read the frame number with `GET /health`.

```sh
curl -fsS -X POST "http://127.0.0.1:$CREALITY_PORT/emulator/advance"
curl -fsS -X POST "http://127.0.0.1:$FLASHFORGE_PORT/emulator/state?status=paused"
curl -fsS -X POST "http://127.0.0.1:$DUET_PORT/emulator/state?status=paused"
curl -fsS -X POST "http://127.0.0.1:$ULTIMAKER_PORT/emulator/state?status=wait_cleanup"
curl -fsS -X POST "http://127.0.0.1:$ULTIMAKER_PORT/emulator/history"
curl -fsS -X POST "http://127.0.0.1:$RAISE3D_PORT/emulator/state?status=paused"
```

The history request loads seven separate UltiMaker records, including four
completed prints, one failure, one cancellation and one unresolved result.
Inspect them with `GET /api/v1/history/print_jobs`. These runs predate a
newly registered printer. To import the six resolved runs, add a Model with
a unique G-code Revision named `sample.gcode` and use **Import from printer**
on that Model. Repeating the import should leave the count at six.

UltiMaker shows 100% during cleanup with an unresolved result. Set its
`status` to `finished`, `aborted` or `failed` to supply the outcome. Set the
other three HTTP emulators to `completed` to finish their prints. Restart
the five containers to reset their readings. Finish in the same shell with
`native_lab down --remove-orphans`. See [printer support](../../docs/provider-support.md#emulator-sources-and-limits)
for the source of each replay and its limits.

### Opt-in Farm Lab integration tests

From the PrintStash checkout run:

```sh
./deploy/manual-testing/bin/farm-lab.sh
```

Requires Bash, Python 3, local Docker with Compose v2 and Buildx Bake, and a
clean sibling checkout of `printstash-tooling` at
`58fad10265638e2801e403a74cf43eb06e53c689`. Set `FARM_TEST_TOOLING` to use
another checkout location. For the frontend checks, use the repo’s Node version
and pnpm. Prepare the host once with
`cd frontend && pnpm install --frozen-lockfile && pnpm exec playwright install --with-deps chromium`.
The first build needs access to the image and
package registries. The running tests use disposable Docker networks, a random
loopback app port and fresh storage. The fast Compose mocks above remain
available independently. A private CI runner with access to the tooling checkout
can run the same command. The test does not publish the tooling or its images.

The command builds the bundled image from this checkout as
`printstash:emulator-test`, then runs the pinned HTTP runner for Klipper, Bambu
LAN, OctoPrint, PrusaLink MK4, Centauri Carbon, MINI+, MK4S, CORE One, Neptune
4, Neptune 4 Plus and Centauri Carbon 2. The runner ingests a shared Revision,
registers each native connection, verifies upload-only against device storage,
and compares PrintStash status and job history with the device through start,
pause, resume, completion and cancellation of a second print.

To run a single profile’s lifecycle and its printer-specific checks, pass the
runner’s profile name, for example:

```sh
./deploy/manual-testing/bin/farm-lab.sh --printer bambu
```

The default exercises all eleven profiles. Each printer-specific check also
runs through the bundled app, with the corresponding emulator as the observer.

| Profiles | Printer-specific checks |
| --- | --- |
| `klipper`, `elegoo-neptune4`, `elegoo-neptune4-plus` | Compare reported XYZ travel limits to the native toolhead, then home X, jog 1 mm and verify the position. Upload and delete a file, checking that the native and synced inventories return to their prior contents. |
| `bambu` | Check FTPS upload and byte size in the synced cache, the guard on deletion, and MQTT tray insertion and removal while an external spool stays loaded. |
| `octoprint` | Verify upload and deletion against the native and synced inventories. Pause from OctoPrint’s VIRTUAL printer and check that PrintStash status and history recognize its simultaneous printing and paused flags. |
| `prusalink`, `prusa-mini`, `prusa-mk4s`, `prusa-core-one` | Identify the native model, register with Digest authentication, transfer a real PrusaSlicer binary G-code fixture without starting, verify its byte size on USB and in PrintStash, then delete it. |
| `elegoo-centauri`, `elegoo-centauri-2` | Transfer G-code larger than one upload chunk over the respective native provider. Start it and verify the heater targets found only in the final chunk, then cancel through PrintStash. |

The command includes the Files component tests and a desktop Chromium test
for each selected model. The browser opens its Fleet card, sends a Revision from
Files, and reopens Jobs after reload. PrusaLink models receive binary G-code.
Klipper-family pages display the native X travel limit, and Bambu displays
the configured AMS material. The observer checks the resulting filename on
each native printer and verifies it stayed idle. Additional Chromium tests resume
an externally paused OctoPrint job and reopen a finished PrusaLink run after
starting a second print of the same file.

The full run creates a fresh Klipper/Bambu project to exercise the running
dispatch worker with imported G-code and live material state.

- A rush ABS job stays queued when Klipper has PLA and Bambu reports PETG
  over MQTT. The next PETG job runs on Bambu, and the ABS file reaches neither
  device.
- A print started directly on Klipper appears as an external run in history.
  Klipper holds a job explicitly assigned to it while Bambu takes the
  automatic job. Native cancellation is recorded against the original run.
- A three-copy batch fills the two printers and leaves the third copy queued.
  After native completion, both beds await operator release. Releasing Klipper
  starts the third copy on that device and preserves both earlier history rows.

Each project removes its containers, network and volumes on exit. Any lane
failing makes the command exit nonzero. Look for the profile names and
`mixed-farm` in its output.

### Manual review with a shared Farm Lab

1. On the lab LAN, open PrintStash at `http://<lab-host>:3470` and Farm Lab at
   `http://<lab-host>:7125/lab`. Read `/lab/openapi.json` for the API contract
   and `/lab/api/v1/state` for available capacity. In **New farm**, use a unique
   run name, then **Add printer** for a ready spare of each needed kind. Record
   the new farm ID and each printer ID and allocation. If a kind has no ready
   spare, leave existing reservations in place.
2. In each allocated printer’s **Connection details**, use its native connection
   and model variant in PrintStash’s **Printers → Add printer**. Give each new
   registration the run name as its group. The PrintStash backend and worker
   need to reach the supplied device hostname (typically on the shared Docker
   network). Klipper and Neptune use Moonraker. OctoPrint and PrusaLink use
   their own HTTP URL and API key. Bambu uses its certificate-matching hostname,
   serial and LAN access code, MQTT TLS on 8883, implicit FTPS on 990 and the
   reported passive ports. Trust the lab CA in the PrintStash processes.
   Centauri Carbon uses its host and mainboard ID, Carbon 2 its host and access
   code. Obtain credentials from the operator. Check Diagnostics before printing.
3. Record the spares’ original materials. Set the Klipper manual feed to PLA
   in PrintStash and the Bambu AMS tray to PETG in Farm Lab. Ingest a uniquely
   named PETG G-code Revision and queue it in PrintStash with automatic routing,
   required material compatibility and **only the temporary group**. Compare
   the selected destination, file, progress, heaters and resulting history with
   the matching spare in Farm Lab.
4. Once your jobs finish, remove only your uploads, registrations and test Model
   from PrintStash and your uploaded files from the allocated devices. Restore
   any changed material or speed. Release your idle spares using their current
   allocations (`POST /lab/api/v1/printers/{id}/release` with `allocation`),
   then archive your empty farm (`POST /lab/api/v1/farms/archive` with its
   `id`). Stop on an allocation mismatch. Releasing a spare preserves its files
   and settings for the next user.

## URLs and deterministic test credentials

| Service | Host URL | Default credential or key |
| --- | --- | --- |
| PrintStash | <http://localhost:3100> | local admin created during setup |
| PrintStash API | <http://localhost:8100/api/v1/health> | none |
| Authentik | <http://localhost:9000> | `akadmin` / `authentik-admin-test` |
| Authentik OIDC discovery | <http://authentik.localhost:9000/application/o/printstash/.well-known/openid-configuration> | public |
| Spoolman | <http://localhost:7912> | no authentication |
| SeaweedFS S3 | <http://localhost:8333> | `printstash-manual` / `printstash-manual-s3-secret` |
| SeaweedFS master | <http://localhost:9333> | no authentication |
| Moonraker emulator | <http://localhost:7125> | no key by default |
| OctoPrint emulator | <http://localhost:5000> | `X-Api-Key: printstash-manual-octoprint-key` |
| PrusaLink emulator | <http://localhost:8080> | `X-Api-Key: printstash-manual-prusalink-key` |
| FlashForge 5M emulator | <http://127.0.0.1:8898> | serial `TEST-5M`, check code `test-code` |
| Creality K1C emulator | `ws://127.0.0.1:9999/` | none |
| Duet 3 SBC emulator | <http://127.0.0.1:8081> | no password |
| UltiMaker emulator | <http://127.0.0.1:8082> | none |
| Raise3D Pro2 emulator | <http://127.0.0.1:10800> | password `test-password` |

All OIDC usernames, passwords, emails, client values, and test API keys can
be overridden in `.env`. Authentik's blueprint creates:

- `printstash-admin` / `printstash-admin-test`, in `printstash-admins`;
- `printstash-user` / `printstash-user-test`, in `printstash-users`.

The API receives `http://authentik.localhost:9000` through a Compose network
alias, while browsers resolve the reserved `.localhost` name to loopback. The
same dual-resolution rule applies to S3 presigned URLs through
`http://seaweedfs.localhost:8333`. Host/container ports **9000 and 8333 are
fixed** because changing either would invalidate the signed issuer or
presigned endpoint. Other published ports are overridable in `.env` and remain
loopback-only. If a local resolver does not honor `.localhost`, add
`127.0.0.1 authentik.localhost seaweedfs.localhost` to the host resolver.

`VAULT_OIDC_ALLOW_INSECURE_HTTP=true` is present only for this local harness.
Never copy it into a production deployment.

## First-run setup and readiness

After `up --wait`, complete the initial local admin setup. The following is an
exact S3-backed setup request; it also saves an admin bearer token for the
remaining API examples:

```sh
requested_storage_backend="${VAULT_STORAGE_BACKEND-}"
set -a; . deploy/manual-testing/.env; set +a
if test -n "$requested_storage_backend"; then VAULT_STORAGE_BACKEND="$requested_storage_backend"; fi
API=http://localhost:${PRINTSTASH_API_PORT:-8100}
SETUP_JSON="$(jq -n \
  --arg s3 "$VAULT_S3_BUCKET" \
  --arg endpoint "$VAULT_S3_ENDPOINT_URL" \
  --arg region "$VAULT_S3_REGION" \
  --arg access "$SEAWEEDFS_ACCESS_KEY" \
  --arg secret "$SEAWEEDFS_SECRET_KEY" \
  --arg backend "${VAULT_STORAGE_BACKEND:-s3}" \
  '{username:"manual-admin",password:"manual-admin-password",email:"manual-admin@example.test",storage_backend:$backend,s3_bucket:$s3,s3_endpoint_url:$endpoint,s3_region:$region,s3_access_key:$access,s3_secret_key:$secret}')"
setup_cookie_file="$(mktemp)"
setup_csrf="$(curl -fsS -X POST "$API/api/v1/setup/session" -H "Origin: $API" -c "$setup_cookie_file" | jq -r .csrf)"
ADMIN_TOKEN="$(curl -fsS -X POST "$API/api/v1/setup" \
  -H "Origin: $API" -H "X-PrintStash-Setup-CSRF: $setup_csrf" -b "$setup_cookie_file" \
  -H 'Content-Type: application/json' --data "$SETUP_JSON" | jq -r .access_token)"
rm -f "$setup_cookie_file"
test -n "$ADMIN_TOKEN" && test "$ADMIN_TOKEN" != null
curl -fsS "$API/api/v1/health" | jq
```

For the SQLite + local write-back mode, run `export VAULT_STORAGE_BACKEND=local`
before this setup block; the preservation line above keeps that override after
loading `.env`. The default block leaves the copied `s3` value unchanged.

For a later shell, obtain the same token with local login:

```sh
ADMIN_TOKEN="$(curl -fsS -X POST "$API/api/v1/auth/login" \
  -H 'Content-Type: application/json' \
  --data '{"username":"manual-admin","password":"manual-admin-password"}' \
  | jq -r .access_token)"
```

With `VAULT_OIDC_ENABLED=true`, run `wait-ready.sh` only with the `identity`
profile and then test both blueprint users in separate browser profiles. The
script proves PrintStash health, Authentik discovery, a non-empty JWKS, and
PrintStash's own `/auth/providers` status. With `VAULT_OIDC_ENABLED=false`,
start without `identity`; the script proves health and the disabled provider
state instead.

## Spoolman seed and integration

Seed deterministic, idempotent data and read it back from the pinned Spoolman
0.26 API:

```sh
set -a; . deploy/manual-testing/.env; set +a
SPOOLMAN_BASE_URL=http://localhost:${SPOOLMAN_PORT:-7912} \
  ./deploy/manual-testing/bin/seed-spoolman.sh
curl -fsS http://localhost:7912/api/v1/vendor | jq
curl -fsS http://localhost:7912/api/v1/filament | jq
curl -fsS http://localhost:7912/api/v1/spool | jq
```

In PrintStash, configure Spoolman with API base URL
`http://spoolman:8000` (not `localhost`) and run filament sync. Verify the
seeded spool is selectable, a print decrements it once, and a repeated status
poll does not decrement it again. The script matches by vendor/name/location,
so rerunning it does not create duplicates.

## External library fixture

The host path in `MANUAL_EXTERNAL_LIBRARY_PATH` is mounted read-write at
`/manual-external`, outside PrintStash's private `/data` tree. It is disposable
test data, not a backup or a source of truth for private storage. Enable the
feature with the local admin token, create a fixture, create the library, and
read it back:

```sh
curl -fsS -X PUT "$API/api/v1/config" -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' --data '{"external_libraries_enabled":true}' | jq .external_libraries_enabled
mkdir -p deploy/manual-testing/external-library/fixture-a
printf '; PrintStash manual fixture\nG1 X1 Y1 E1\n' \
  > deploy/manual-testing/external-library/fixture-a/manual.gcode
chmod -R u+rwX,go+rX deploy/manual-testing/external-library
LIBRARY_JSON='{"name":"Manual external fixture","root_path":"/manual-external","enabled":true,"scan_schedule":"","watch_mode":"off","collection_mode":"mirror"}'
LIBRARY="$(curl -fsS -X POST "$API/api/v1/libraries" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  --data "$LIBRARY_JSON")"
LIBRARY_ID="$(jq -r .id <<<"$LIBRARY")"
JOB_ID="$(curl -fsS -X POST "$API/api/v1/libraries/$LIBRARY_ID/scan" \
  -H "Authorization: Bearer $ADMIN_TOKEN" | jq -r .job_id)"
for attempt in $(seq 1 30); do
  JOB_JSON="$(curl -fsS "$API/api/v1/jobs/$JOB_ID" -H "Authorization: Bearer $ADMIN_TOKEN")"
  JOB_STATE="$(jq -r .state <<<"$JOB_JSON")"
  case "$JOB_STATE" in completed|failed|cancelled) break;; esac
  sleep 1
done
test "$JOB_STATE" = completed
printf '%s\n' "$JOB_JSON" | jq
curl -fsS "$API/api/v1/libraries" -H "Authorization: Bearer $ADMIN_TOKEN" | jq
```

For a collision check, copy identical bytes under a second name and trigger a
second scan. Read `last_scan_summary` plus the resulting model/file list and
confirm the duplicate policy is deterministic and source files remain intact:

```sh
cp deploy/manual-testing/external-library/fixture-a/manual.gcode \
  deploy/manual-testing/external-library/fixture-a/manual-copy.gcode
COLLISION_JOB_ID="$(curl -fsS -X POST "$API/api/v1/libraries/$LIBRARY_ID/scan" \
  -H "Authorization: Bearer $ADMIN_TOKEN" | jq -r .job_id)"
for attempt in $(seq 1 30); do
  COLLISION_JOB_JSON="$(curl -fsS "$API/api/v1/jobs/$COLLISION_JOB_ID" \
    -H "Authorization: Bearer $ADMIN_TOKEN")"
  COLLISION_STATE="$(jq -r .state <<<"$COLLISION_JOB_JSON")"
  case "$COLLISION_STATE" in completed|failed|cancelled) break;; esac
  sleep 1
done
test "$COLLISION_STATE" = completed
printf '%s\n' "$COLLISION_JOB_JSON" | jq
curl -fsS "$API/api/v1/libraries/$LIBRARY_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN" | jq .last_scan_summary
curl -fsS "$API/api/v1/models?limit=100" \
  -H "Authorization: Bearer $ADMIN_TOKEN" | jq
```

Delete the index and prove the source was not deleted, then remove only the
fixture directory during cleanup:

```sh
curl -fsS -X DELETE "$API/api/v1/libraries/$LIBRARY_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN" | jq
test -f deploy/manual-testing/external-library/fixture-a/manual.gcode
rm -rf deploy/manual-testing/external-library/fixture-a
```

If a host-created fixture is unreadable in the container, repair only this
scoped directory with `chmod -R u+rwX,go+rX`; do not broaden permissions on the
repository or Docker volumes.

## Release, backup, upgrade, and rollback

Run the repository manual checklist against <http://localhost:3100>, including
uploads, previews, S3 downloads, trash/restore, search, collections, tags,
documents, auth, Spoolman, and each emulator. Inspect logs before sign-off:

```sh
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env logs --tail=200 api frontend seaweedfs spoolman
```

### Integrated backup/restore

Run the following flow in either PostgreSQL+S3 or SQLite+S3 mode. Use the
capability endpoint and verify the configured backend reports both create and
restore support. For PostgreSQL, the database in the archive is a portable
SQLite-format snapshot; restoring the archive applies it to the configured
PostgreSQL database.

In either mode, create and verify a PrintStash backup from the UI or API. With
`ADMIN_TOKEN` set:

```sh
AUTH_HEADER="$(printf '%s %s %s' 'Authorization:' 'Bearer' "$ADMIN_TOKEN")"
curl -fsS -X POST "$API/api/v1/backups" \
  -H "$AUTH_HEADER" | tee /tmp/printstash-backup.json | jq
JOB_ID="$(jq -r .job_id /tmp/printstash-backup.json)"
JOB_STATE=""
BACKUP_JOB_JSON=""
ATTEMPT=0
while [ "$ATTEMPT" -lt 120 ]; do
  BACKUP_JOB_JSON="$(curl -fsS "$API/api/v1/jobs/$JOB_ID" -H "$AUTH_HEADER")"
  JOB_STATE="$(printf '%s' "$BACKUP_JOB_JSON" | jq -r .state)"
  case "$JOB_STATE" in
    completed) break ;;
    failed|cancelled) printf 'Backup Job ended in state %s\n' "$JOB_STATE" >&2; exit 1 ;;
  esac
  ATTEMPT=$((ATTEMPT + 1))
  sleep 1
done
test "$JOB_STATE" = completed
printf '%s\n' "$BACKUP_JOB_JSON" | tee /tmp/printstash-backup-job.json | jq
BACKUP_ID="$(printf '%s' "$BACKUP_JOB_JSON" | jq -r .result.backup_id)"
curl -fsS -X POST "$API/api/v1/backups/$BACKUP_ID/verify" \
  -H "$AUTH_HEADER" | jq
mkdir -p deploy/manual-testing/evidence/integrated-backup
curl -fsS "$API/api/v1/backups/$BACKUP_ID/download" \
  -H "$AUTH_HEADER" \
  -o "deploy/manual-testing/evidence/integrated-backup/$BACKUP_ID.tar.gz"
test -s "deploy/manual-testing/evidence/integrated-backup/$BACKUP_ID.tar.gz"
sha256sum "deploy/manual-testing/evidence/integrated-backup/$BACKUP_ID.tar.gz"
curl -fsS "$API/api/v1/backups/capabilities/database" \
  -H "$AUTH_HEADER" | jq
```

The capability response must report `create_supported: true` and
`restore_supported: true` for the configured backend (`sqlite` or `postgresql`).
Keep the backup archive outside Docker volumes before any reset. To exercise restore,
change a known marker in the UI, then restore the saved archive and verify the
marker reverted (the endpoint is destructive and requires the admin token):

```sh
curl -fsS -X POST "$API/api/v1/backups/$BACKUP_ID/restore" \
  -H "$AUTH_HEADER" | tee /tmp/printstash-restore.json | jq
curl -fsS "$API/api/v1/backups/$BACKUP_ID/verify" \
  -H "$AUTH_HEADER" | jq
```

### Optional operator-managed PostgreSQL + S3 snapshot

This optional `pg_dump` procedure creates an operator-managed snapshot outside
PrintStash's integrated archive. Before upgrading or resetting, export the
database and SeaweedFS volume to the ignored evidence directory. The top-level
Compose name makes the volume name deterministic:

```sh
set -a; . deploy/manual-testing/.env; set +a
mkdir -p deploy/manual-testing/evidence/pre-upgrade
docker volume inspect printstash-manual_printstash_manual_seaweedfs
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env exec -T printstash-db \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom \
  > deploy/manual-testing/evidence/pre-upgrade/printstash.dump
docker run --rm \
  -v printstash-manual_printstash_manual_seaweedfs:/from:ro \
  -v "$PWD/deploy/manual-testing/evidence/pre-upgrade:/to" alpine:3.20 \
  sh -c 'tar czf /to/seaweedfs.tgz -C /from .'
sha256sum deploy/manual-testing/evidence/pre-upgrade/printstash.dump \
  deploy/manual-testing/evidence/pre-upgrade/seaweedfs.tgz
```

The dump and object snapshot are one rollback point; restore both together.
Stop API/frontend first, restore the object volume, recreate the PostgreSQL
database, and restore the dump:

```sh
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env stop api frontend
docker run --rm \
  -v printstash-manual_printstash_manual_seaweedfs:/to \
  -v "$PWD/deploy/manual-testing/evidence/pre-upgrade:/from:ro" alpine:3.20 \
  sh -c 'find /to -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; tar xzf /from/seaweedfs.tgz -C /to'
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env exec -T printstash-db \
  psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$POSTGRES_DB' AND pid <> pg_backend_pid();" \
  -c "DROP DATABASE IF EXISTS \"$POSTGRES_DB\";" \
  -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\";"
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env exec -T printstash-db \
  pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner \
  < deploy/manual-testing/evidence/pre-upgrade/printstash.dump
```

### Exact previous release → candidate upgrade

The harness keeps source builds and release images under the same local image
names. This example tests v0.12.2 as the previous release and the current
checkout as `candidate`, while retaining volumes:

```sh
PREVIOUS_VERSION=0.12.2
docker pull ghcr.io/xiao-villamor/printstash-api:$PREVIOUS_VERSION
docker pull ghcr.io/xiao-villamor/printstash-frontend:$PREVIOUS_VERSION
docker tag ghcr.io/xiao-villamor/printstash-api:$PREVIOUS_VERSION printstash-manual-api:previous
docker tag ghcr.io/xiao-villamor/printstash-frontend:$PREVIOUS_VERSION printstash-manual-frontend:previous
PRINTSTASH_IMAGE_TAG=previous docker compose -p printstash-manual \
  -f deploy/manual-testing/compose.yml --env-file deploy/manual-testing/.env \
  --profile identity up --wait --no-build
./deploy/manual-testing/bin/wait-ready.sh deploy/manual-testing/.env
# Seed a marker and exercise the old release. Capture this exact paired
# PostgreSQL+S3 checkpoint before switching image tags.
mkdir -p deploy/manual-testing/evidence/pre-upgrade
set -a; . deploy/manual-testing/.env; set +a
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env exec -T printstash-db \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom \
  > deploy/manual-testing/evidence/pre-upgrade/printstash.dump
docker run --rm -v printstash-manual_printstash_manual_seaweedfs:/from:ro \
  -v "$PWD/deploy/manual-testing/evidence/pre-upgrade:/to" alpine:3.20 \
  sh -c 'tar czf /to/seaweedfs.tgz -C /from .'
PRINTSTASH_IMAGE_TAG=candidate docker compose -p printstash-manual \
  -f deploy/manual-testing/compose.yml --env-file deploy/manual-testing/.env \
  --profile identity up --wait --build
./deploy/manual-testing/bin/wait-ready.sh deploy/manual-testing/.env
```

The final `up --build` uses `PRINTSTASH_IMAGE_TAG=candidate`, builds the
current source into the candidate image names, and retains every volume. Re-run
the checklist and verify the marker, database rows, and S3 objects survived.
For a PostgreSQL rollback, stop API/frontend and restore the paired dump/object
snapshot above, then start again with
`PRINTSTASH_IMAGE_TAG=previous ... up --wait --no-build`. For SQLite rollback,
use the paired SQLite PrintStash backup and object snapshot; do not mix a
PostgreSQL dump with SQLite data.

### Reset and teardown

`down` retains volumes. Before the destructive reset, copy any needed database
dump, S3 archive, and PrintStash backup outside `deploy/manual-testing` (for
example to an encrypted local release-evidence directory). This bounded copy
is an explicit safety checkpoint:

```sh
EVIDENCE_BACKUP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/printstash-manual-evidence.XXXXXX")"
cp -a deploy/manual-testing/evidence/. "$EVIDENCE_BACKUP_DIR/"
echo "Release evidence copied to $EVIDENCE_BACKUP_DIR; verify it before reset."
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env down
```

Only after confirming those exports are outside Docker volumes, reset this
disposable project:

```sh
docker compose -p printstash-manual -f deploy/manual-testing/compose.yml \
  --env-file deploy/manual-testing/.env down -v --remove-orphans
```

This permanently removes the project volumes (PostgreSQL, Authentik,
Spoolman, SeaweedFS, files, thumbnails, staging, database, and backups). It
does not remove the checked-out source or the ignored evidence/fixture files.

## Limitations

- HTTP and deterministic credentials are intentional local-test concessions;
  there is no TLS, mail delivery, reverse proxy, or production hardening.
- Spoolman has no authentication in this harness and is loopback-only.
- Authentik blueprints reconcile asynchronously; `wait-ready.sh` checks the
  actual discovery/JWKS/provider contract and times out after 180 seconds.
- Emulators model provider contracts and state transitions, not firmware,
  hardware faults, MQTT/Bambu devices, cameras, or real printer TLS.
- S3 snapshots are raw SeaweedFS volume archives. Keep the database dump and
  object archive from the same point in time; restoring only one can leave
  dangling rows or objects.
