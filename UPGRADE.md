# PrintStash Upgrade Guide

## 0.19.0 notes

Before installing 0.19.0, check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for the published release. See the [changelog](CHANGELOG.md#0190) for the full scope.

- Verify a backup of the application database, managed files, configuration, and
  secrets. Back up files indexed from Library sources separately and keep the
  previous image.
- Stop all API and worker processes before changing the image, then restart
  them together on the same version.
- Startup applies the application database migrations. Allow time for them
  on a large print history. Queued work resumes.
- After the start, PrintStash rebuilds print analytics and the text search
  index once, and reads G-code metadata again in the background. Some
  statistics panels may be unavailable meanwhile. Print history is preserved.
- For rollback, stop every process and restore the pre-upgrade database and
  managed files before starting the 0.18.0 image. An older image cannot open
  the migrated database. Discard the engine state too: the `-dbos` SQLite file
  with its `-wal` and `-shm` files, or the PostgreSQL `dbos` schema.
- If Spoolman consumption write-back is already on, prints you send to a Bambu
  Lab printer start deducting the slicer's estimate from the spools you chose.
  Turn write-back off in **Settings → Spoolman** before the upgrade if you do not want this.
  See [how it is worked out](docs/provider-support.md#bambu-lab-printers).
- When the image starts as root, programs it runs can no longer gain extra
  permissions after it switches to `PUID`/`PGID`. Containers started directly
  as another user need [`no-new-privileges`](docs/deployment.md) for the same protection.
- The browser extension is installed separately from the server. Update it to
  get its changes.
- Upgrading from 0.17.1 or earlier also applies the [0.18.0 notes](#0180-notes).

## 0.18.0 notes

Before installing 0.18.0, check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for the published release. See the [changelog](CHANGELOG.md#0180) for the full scope.

- Verify a backup of the application database, managed files, configuration, and
  secrets. Back up files indexed from Library sources separately and keep the
  previous image.
- Stop all API and worker processes before changing the image, then restart
  them together on the same version.
- Startup applies the application database migrations and updates the DBOS
  engine schema to 3.9.0. Queued work resumes.
- For rollback, stop every process and restore the pre-upgrade database and
  managed files before starting the 0.17.1 image. An older image cannot open
  the migrated database. Discard the engine state too: the `-dbos` SQLite file
  with its `-wal` and `-shm` files, or the PostgreSQL `dbos` schema.
- The all-in-one image must start as root, because it runs its camera gateway
  as the reserved user `10002`. PrintStash still runs as `PUID`/`PGID`, which
  cannot be `10002`. If you set a Docker `user:`, also set
  `VAULT_CAMERA_GATEWAY_URL=` to run [without the gateway](docs/cameras.md). The
  TrueNAS app already does.
- If your reverse proxy sets its own Content-Security-Policy, add
  `'wasm-unsafe-eval'` to `script-src` so 3D previews can load.
- API clients must send `If-Match` when they delete a printer file, and read
  `support_notes` instead of `support_level`. The changelog lists the other
  API changes.
- The browser extension is installed separately from the server. Update it to
  get its changes.
- Upgrading from 0.16.0 or earlier also applies the [0.17.0 notes](#0170-notes).

### 0.18.0: storage indexes and printer telemetry

Migration `42223f5020db` replaces secondary indexes on storage
ownership records and deletion requests. It keeps existing receipts and
uniqueness constraints. Allow time for the index build. SQLite writers
can wait, and PostgreSQL can block reads and writes to the affected tables.

New telemetry Jobs carry the sampling interval in their subject. Older
workers cannot read that format. On restart, PrintStash reuses a reading
already committed to DuckDB. If an older Job has no saved reading and its
original interval is unknown, the gap remains in the history.

See [ZIP import progress and temporary space](docs/deployment.md#zip-import-progress-and-temporary-space)
for the current limits on unpacking selected files.

### 0.18.0: Spoolman changes

The upgrade adds consumption records for new print attempts. Existing prints
are never charged retroactively. Write-back remains optional and the old **Write back anyway**
override no longer authorizes a deduction. Older clients may still send
`write_force`. The server ignores it and reports it as false.

Spool numbers belong to one Spoolman installation. A job already in the
queue can still print after the upgrade, but a legacy selection cannot
authorize a new automatic deduction. Check **Settings → Spoolman** for
consumption to review. Update API clients to send the inventory reference
with new selections as described in the linked guide.

Check tracking for each Moonraker printer before relying on automatic
deductions. If an earlier version may have counted a print twice, compare the
original print and inventory records before changing any balance.
See [Spoolman consumption](docs/provider-support.md#spoolman-consumption).

## 0.17.1 notes

Before installing 0.17.1, check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for the published release. See the [changelog](CHANGELOG.md#0171) for the full scope.

- Verify a backup as for any upgrade, and keep the previous image.
- Stop all API and worker processes before changing the image, then restart
  them together on the same version.
- 0.17.1 adds no application database migration and no new setting. For
  rollback from 0.17.1 to 0.17.0, restart the 0.17.0 image.
- The browser extension is installed separately from the server. Update it to
  get its fixes.
- Upgrading from 0.16.0 or earlier also applies the [0.17.0 notes](#0170-notes).

## 0.17.0 notes

Before installing 0.17.0, check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for the published release. See the [changelog](CHANGELOG.md#0170) for the full scope.

- Verify a backup of the application database, managed files, configuration, and
  secrets. Back up files indexed from Library sources separately and keep the
  previous image.
- Stop all API and worker processes before changing the image, then restart
  them together on the same version.
- Startup applies application database migrations for the Statistics catalog,
  print failure categories, printer telemetry settings and Library source
  options. On SQLite, an installation upgraded to 0.16.0 also gets back the
  database triggers that release lost. With the DuckDB analytics database,
  which the default Compose file configures, Statistics builds its catalog
  from print history in the background after the upgrade.
- Library sources enrolled by an earlier release keep write-back on. Sources
  added from 0.17.0 are read-only unless write-back is turned on in Settings.
- Printer telemetry samples every 30 seconds by default. See
  [Printer telemetry interval](#printer-telemetry-interval) to keep 5 seconds.
- 0.17.0 is the first release under the Elastic License 2.0. Earlier releases
  keep the GNU AGPL-3.0 they were published under.
- For rollback, stop every process and restore the pre-upgrade backup before
  restarting the 0.16.0 image.

For an upgrade to the previous release, use the [0.16.0 notes](#0160-notes).

## Switching from ClickHouse to DuckDB

This applies to installations that ran a development build with ClickHouse
analytics. A retained ClickHouse URL pauses the analytics projection and
telemetry sampling. The vault and Statistics stay available through the
transactional SQLite or PostgreSQL database. The health details report
`legacy_configuration` until the URL is changed.

1. Before replacing the old build, use its Backups screen to create and verify
   a full PrintStash backup while ClickHouse is still reachable. If telemetry
   was collected, check the ZIP for `printer-telemetry.jsonl`. Keep the backup,
   the old build and the ClickHouse volume until you have verified recovery.
   Raw printer readings can only be recovered from the old ledger or a backup
   containing it.
2. Quiesce writes when taking the final backup if you plan to restore it to the
   production vault. Stop all old API and worker processes. Remove the
   ClickHouse Compose profile, `VAULT_ANALYTICS_READ_URL` and the old service
   credentials from the new deployment. Keep the existing transactional
   database and vault volume.
3. For one unified process, set `VAULT_PROCESS_ROLE=all`,
   `VAULT_API_RUNS_JOBS=true` and
   `VAULT_ANALYTICS_URL=duckdb:///analytics/prints.duckdb`. Use one API server
   process with a private DuckDB file. From source, install the `analytics`
   extra. The reconciler rebuilds the print facts, dimensions and monthly
   totals from the transactional vault, including frozen costs. An existing
   DuckDB installation may also rebuild its projection after the upgrade, while
   keeping its telemetry ledger.
4. To recover the archived readings, restore the verified PrintStash backup on
   the unified DuckDB deployment. The restore recovers the raw ledger and
   rebuilds temperature rollups. A full restore also returns the vault to the
   backup's point in time. Use a separate unified vault to recover or inspect
   historical readings if the production vault has newer writes. Check the
   readings for a known printer and time range before removing the old service
   or volume. Set the intended telemetry retention before resuming sampling,
   so the normal retention job keeps the historical period you need.

Keep `VAULT_ANALYTICS_URL` empty on split API and worker deployments. With a
DuckDB URL present, those roles report `unsupported_topology` and continue
running the transactional vault. Keep any telemetry-bearing backup for restore
on a unified deployment, since restoring it requires a DuckDB destination.

## Printer telemetry interval

From 0.17.0, PrintStash samples printer telemetry every 30 seconds instead of
every 5 seconds. Earlier readings keep their 5-second coverage, and charts and
thermal summaries mix both intervals correctly. To keep sampling every 5
seconds, choose it under **Settings → Maintenance → Printer telemetry
sampling**, or set `VAULT_ANALYTICS_TELEMETRY_INTERVAL=5s`. A choice saved in
Settings wins over the environment. The DuckDB telemetry tables gain a
`cadence_seconds` column at startup; no rebuild is needed.

## 0.16.0 notes

Before installing 0.16.0, check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for the published release. See the [changelog](CHANGELOG.md#0160) for the full scope.

- Verify a backup of the application database, managed files, configuration, and
  secrets. Back up files indexed from Library sources separately and keep the
  previous image.
- Stop all API and worker processes before changing the image, then restart
  them together on the same version.
- Startup applies application database migrations and upgrades the DBOS engine
  schema to 3.7.0. Queued work resumes from the application database.
- For rollback, stop every process and restore the pre-upgrade backup. A DBOS
  3.3.0 process may be unable to read the upgraded engine database. See the
  [DBOS rollback note](CHANGELOG.md#0160) before restarting the earlier image.

For an upgrade to the previous release, use the [0.15.1 notes](#0151-notes).

### Intermittent DBOS error on restart

Up to 0.16.0, any restart with background work pending can log
`reconciler nudge failed` with `KeyError: <LaneName.RECONCILE: 'reconcile'>` (or
another lane) while DBOS is starting. It is not limited to an upgrade from 0.14.0.
The server finishes starting after this error and the work resumes. Check
`/api/v1/health`, then confirm that pending work progresses in Tasks. If the
server stays unhealthy or work stalls, keep the full startup log when reporting
the issue. From 0.17.0, startup waits for the lanes to be registered instead.

## Upgrading with legacy background jobs

When upgrading from 0.13 or earlier to a build with the fix for issue #656,
PrintStash preserves jobs recorded with the old `generic` kind as upload
history. The container applies the repair on startup. For source installs,
run `uv run python -m app.db.migrate` from `backend/`. The
[0.14.0 volume-layout instructions](#0140-one-data-volume) still apply.

If an earlier attempt failed with `ck_jobs_kind_values` or a retry reports
that `_alembic_tmp_artifact_derivatives` already exists, stop all API and
worker processes. Restore the pre-upgrade database from your verified backup
before starting the fixed build. If the failed attempt also changed the
managed files, restore those from the same backup.

## 0.15.1 notes

[PrintStash v0.15.1](https://github.com/xiao-villamor/PrintStash/releases/tag/v0.15.1)
is available for Linux AMD64 and ARM64. Use image tag `0.15.1` when upgrading
to this release. See the [changelog](CHANGELOG.md#0151) for the included changes.

- Create and verify a backup of the database and managed files. Back up
  Library source originals separately, and retain the previous image.
- Stop every API and worker process, then upgrade and restart them together
  on the same image. Never use `docker compose down -v`.
- Allow background work to refresh metadata and previews whose processing
  recipes changed, including plate information for existing 3MF projects.
  Similar Models recomputes existing fingerprints on its next analysis to add
  surface-cloud data; allow extra time for that first run.
- Verify sign-in, library browsing, a model upload, previews, any configured
  Library source, and backup creation and verification after startup.
- For rollback, stop all processes and restore the pre-upgrade database and
  managed files before starting the previous image.

Installations coming from before the 0.15 series must also follow the
[previous upgrade requirements](#0150-notes), including Python 3.14 for source
installs, DBOS migration and coordinated restarts. Installations on 0.13.x or
earlier also need the [volume-layout migration](#0140-one-data-volume).

## 0.15.0 notes

**Back up before upgrading. Every model file is re-derived in the background;
a large library on a 4 GB NAS can keep the CPU busy for hours. Rollback requires
restoring the pre-upgrade application database and managed files.**

Back up the application database and managed files, and retain the previous
image. Stop every API and worker process and restart them on the same new
image. Derivation queues do not need to drain first. DBOS 3.3.0
migrates its disposable engine state; read the [rollback instructions](#0150-dbos-30)
before starting the upgrade. Do not use `docker compose down -v`.

Docker installations need no host Python change. Source installations require
Python 3.14 or newer. The unified image includes optional GPU support; existing
CPU-only installations continue to work. Device access and memory budgets are
documented in [Optional portable compute](docs/compute.md).

The default native mesh concurrency now follows the usable CPUs and memory,
up to eight jobs. Settings → Background work → Worker settings can override
that count; Automatic restores the CPU-and-memory default. On a constrained NAS,
review this setting and the memory budgets before starting a large import.
ZIP previews can now start before the import finishes; search indexing still
waits until it ends. 3MF and STEP producers have newer recipes in this release,
so the earlier rehearsal's recipe numbers and processing times are historical,
not predictions for the current build.

After startup, verify sign-in, library browsing, an upload, a Library source
scan if configured, previews, and backup creation and verification. Review any
processing refusals in Tasks and Settings. Upgrading from 0.13.x or earlier
also requires the [0.14.0 volume-layout instructions](#0140-one-data-volume).

<a id="unreleased-bounded-import-windows"></a>

## 0.15.0: bounded import windows

In 0.15.0, batch imports materialized one disposable entry at a time. The positive settings
`VAULT_INGESTION_BATCH_MAX_FILES=4` and `VAULT_INGESTION_BATCH_MAX_MB=512` set
per-import upper bounds.
A selected entry larger than the byte bound is refused before extraction.
Archive containers and durable upload sources have separate existing limits.

The application migration adds an `ingestion_entries` table and indexes on
SQLite and PostgreSQL. Existing Models, Artifacts and Jobs remain in place;
SQLite remains the default. No database-engine conversion is required.
Stop API and workers together before upgrading, then restart on the same image
so every writer participates in per-entry confirmation. Back up before upgrading
as usual. Existing reviewed ZIP validation is retained.

<a id="unreleased-request-command-capacity"></a>

## 0.15.0: request command capacity

File acceptance now has a separate per-API-process command limit. The default
`VAULT_API_COMMAND_CONCURRENCY=8` accepts values from 1 through 128; add it to
your API environment override to tune concurrent SQL and storage commands. It
does not change background Job lane limits. A streamed request waiting for its
next body chunk holds neither a command token nor a SQL Session.

Restart the API on the new image. This change adds no database migration or
derivative recipe; SQLite remains the default and existing data stays in place.

<a id="unreleased-python-314"></a>

## 0.15.0: Python 3.14

Source installations of the application and shared core require Python 3.14 or
newer. Recreate the backend virtual environment with Python 3.14 and run
`uv sync --all-groups` before restarting API and worker processes. Development,
CI and official images use Python 3.14.10; image installations need no host Python
upgrade. Earlier Python runtimes are no longer supported.

<a id="unreleased-derivative-scheduling"></a>

## 0.15.0: derivative scheduling

SQLite remains the default; this upgrade does not move data to PostgreSQL.
The additive application migrations preserve existing Artifacts, scan positions
and Job execution facts while adding discovery turns, recent cursor fields,
timestamp indices and a nullable backfill admission epoch. The new reservation
is separate from accepted execution epochs and does not spend a retry attempt.

Derivation queues now share bounded interactive/backfill allowances and use FIFO
engine dispatch. You do not need to drain them first: stop every API and worker
process and restart them on the new image together. On start, derivation work
that is still waiting under the previous version's ordering is given the new
neutral rank and runs in arrival order; work already handed to a worker is left
alone, and no Job, managed file or admission receipt is touched. The native
resource receipt format also changes; no old application process may continue
admitting native or prepared-source work during restart. Existing previews
remain usable; no new recipe is introduced by scheduling.

If the engine database cannot be read at that point, startup stops with
`derivation_queue_unreadable`; fix the access problem and start again. A
database that DBOS cannot migrate stops with `engine_database_unmigratable` and
the steps to recover: engine state is disposable, so with all processes stopped
it may be moved aside and rebuilt; unfinished application Jobs then replay
through the reconciler, and engine checkpoints are lost.

<a id="unreleased-dbos-30"></a>

<a id="0150-dbos-30"></a>

## 0.15.0: DBOS 3.3.0

The embedded background engine upgrades from DBOS 2.31.1 to 3.3.0. Its first
startup automatically migrates the engine database on SQLite and PostgreSQL;
saved workflow inputs and results remain readable, and queued Jobs can resume.
The periodic reconciler now uses a persistent schedule, recreated after restore.

- **Stop every API and worker process before upgrading.** Upgrade them together
  before restarting. DBOS 2 and 3 must not run concurrently with the same
  application version against the shared engine database. The default Compose
  deployment should use `docker compose down` followed by the new image's
  `docker compose up -d`; never use `down -v`.
- **Roll back by restoring the pre-upgrade copy.** This release migrates the
  application database too, and an older image refuses to start on it
  (`Can't locate revision identified by …`); DBOS 2 also cannot read what
  DBOS 3 wrote. Discarding only the engine state is therefore not enough. To
  go back, stop every process, restore the application database and managed
  files from the copy taken before the upgrade, discard the engine state (the
  SQLite sibling whose filename adds `-dbos` before the application database's
  suffix, with its `-wal` and `-shm` sidecars, or the PostgreSQL `dbos`
  schema), then start the previous image. Anything added after the upgrade is
  not in that copy. A backup restore discards and rebuilds engine state the
  same way.
- **Previews are prepared again after the upgrade.** New thumbnail and
  metadata recipes re-derive every model file in the background. Browsing and
  imports keep working meanwhile. Processing time depends on geometry and
  hardware; a large library on a 4 GB NAS can keep the CPU busy for hours.
  Allow the background queue to settle before judging steady-state load.

See the [DBOS upgrade guide](https://docs.dbos.dev/python/upgrading).

## 0.14.0: background work on a durable engine

Background work now runs as Jobs on an embedded engine (DBOS). Nothing new has
to be installed or configured for the default single-container deployment.

- **Finish or cancel imports first.** Work that is queued or running when you
  upgrade is not carried over: those Jobs are marked failed with a message
  saying so, and the files they had staged are reclaimed by the usual staging
  cleanup. Retry them after the upgrade.
- **Previews and metadata are kept.** Existing thumbnails and metadata are
  recorded as already derived, so the library is not re-rendered. Meshes that
  never had geometry are derived in the background after startup.
- **Engine state is disposable.** On SQLite it is `printstash-dbos.sqlite`
  beside the vault database; on PostgreSQL the `dbos` schema of the same
  database. It is not part of a backup, and a restore rebuilds it. Do not copy
  it between installations.
- **API changes for scripts and integrations.** Poll `GET /api/v1/jobs/{id}`
  instead of `/api/v1/ingest/jobs/{id}`. Job states are `queued`, `running`,
  `interrupted`, `completed`, `failed` and `cancelled`. `POST /api/v1/backups`
  returns `202` with a `job_id`; the finished Job's `result` is the backup.
  `POST /api/v1/files/thumbnails/rebuild` is replaced by
  `POST /api/v1/admin/work/derivatives/thumbnail/regenerate` with
  `{"mode": "all"}`. A binary G-code toolpath that is still being prepared
  answers `202` with `{"state": …}`. Pending Imports report `job_id`.
- **Optional workers.** On PostgreSQL, with one volume every process mounts
  (`VAULT_SHARED_STORAGE=true`), you can add
  `python -m app.worker` processes: `docker-compose.advanced.yml --profile workers`
  runs them; see
  [Background work and workers](docs/deployment.md#background-work-and-workers).
  A worker never migrates; it waits for the API, which migrates on start.
- **`VAULT_INGEST_WORKER_COUNT` is gone.** Nothing read it; uploads committed
  at once are `VAULT_JOBS_INGEST_CONCURRENCY` (default 2), or Settings →
  Background work.

## 0.14.0: Model Family removal

This upgrade removes the Model Families feature and its database tables. Back up
both the database and managed storage before upgrading if you need to retain
Family names, roles, comparison measurements, or uploaded covers. The migration
keeps every Model, Artifact, G-code Revision, print job, Collection, and Multipart
Model; Family relationship metadata is not restored by a downgrade. Existing
portable archives remain importable for their Models and Multipart Models, but
Family entries and views filtered by Family are skipped.
Uploaded Family cover blobs may remain in managed storage without a live
reference after the database tables are removed.

## 0.14.0: canonical Artifact downloads

Clients using `/api/v1/files/{id}/download-url` or `download-direct` must use
`/api/v1/files/{id}/download` and follow temporary redirects. Authentication is
still required. Browser provider delivery needs readable CORS configuration;
without it, downloads continue through the API. See [Artifact downloads](docs/artifact-delivery.md).


This guide covers supported self-hosted upgrades. SQLite plus local filesystem
storage remains the default. Always upgrade from a fresh backup and retain the
previous application image until validation is complete.

## 0.14.0: one data volume

Both Compose files now mount **one** volume, `printstash`, at `/data` instead of
five (`printstash_data`, `printstash_thumbs`, `printstash_db`,
`printstash_staging`, `printstash_backups`). With staging and the library on one
mount, imports publish by hard link instead of copying every file; see
[Data and host folders](docs/deployment.md#data-and-host-folders). PrintStash
does not migrate the old volumes itself: a new `docker-compose.yml` against old
volumes starts **empty, at first-run setup**, while the old volumes stay
untouched. Move the data once, before starting the new file.

**Unraid, CasaOS and other dashboards** that map one folder to `/data`: nothing
to do.

**Host folders** that were already `<folder>/files`, `<folder>/thumbs`,
`<folder>/db`, `<folder>/staging` and `<folder>/backups`: replace the five
mounts with `<folder>:/data`. Nothing is copied.

**Named volumes** (the default files): copy them into the new volume once. This
needs free space equal to your data.

```bash
# In your install directory, with the old docker-compose.yml still in place:
docker compose down             # never `down -v`
docker volume ls --filter name=printstash_

# Replace docker-compose.yml with the new file, then create (not start) the
# stack so Compose owns the new volume:
docker compose up --no-start

P=printstash    # your project name: the prefix `docker volume ls` showed
docker run --rm \
  -v "${P}_printstash_db:/from/db:ro" \
  -v "${P}_printstash_data:/from/files:ro" \
  -v "${P}_printstash_thumbs:/from/thumbs:ro" \
  -v "${P}_printstash_staging:/from/staging:ro" \
  -v "${P}_printstash_backups:/from/backups:ro" \
  -v "${P}_printstash:/to" \
  alpine sh -c 'cp -a /from/. /to/'

docker compose up -d
```

`cp -a` keeps owners, permissions and timestamps, and the storage-root markers
travel with the files, so the library opens as the same installation. Check
that your models, thumbnails and backups are there, then remove the five old
volumes with `docker volume rm`. For `docker-compose.advanced.yml`, add
`-f docker-compose.advanced.yml` to each `docker compose` command.

If you set `VAULT_DATA_DIR`, `VAULT_THUMB_DIR`, `VAULT_STAGING_DIR` or
`VAULT_BACKUP_DIR` yourself, they still work as per-directory overrides. Keep
staging on the same mount as the library, or imports fall back to copying.

## 0.14.0: fewer Compose files

The repository root now has two Compose files. `docker-compose.yml` runs
PrintStash as **one container** (web UI + full API, image
`ghcr.io/xiao-villamor/printstash`); `docker-compose.advanced.yml` is the old
two-container stack with every setting wired. If you downloaded a Compose file
with `curl` into your own directory, nothing changes until you replace it.

If you run PrintStash **from a git checkout**, check which file you used before
pulling:

| You used | Use now |
| --- | --- |
| `docker-compose.simple.yml` | `docker-compose.yml` (one container; plain `docker compose up -d --remove-orphans`) |
| `docker-compose.yml` (plain `docker compose`) | `docker-compose.advanced.yml` — the old default moved here. **Add `-f docker-compose.advanced.yml` to every command**, or the new `docker-compose.yml` starts without your `.env` settings (PostgreSQL, S3, SSO, secrets) |
| `docker-compose.light.yml` | `docker-compose.yml`, or `docker-compose.advanced.yml` with the `printstash-api-lite` image to keep the smaller image or your `.env` values |
| `docker-compose.prod.yml` | `docker-compose.advanced.yml` with a `.env` that sets `VAULT_JWT_SECRET`, `VAULT_SETUP_MODE=disabled` and `VAULT_SESSION_COOKIE_SECURE=true`; bind the port to `127.0.0.1` as its comment shows |
| `docker-compose.build.yml` / `docker-compose.light.build.yml` | Uncomment the `build:` blocks in `docker-compose.advanced.yml` |
| `docker-compose.unified.yml` | `docker-compose.yml` (same content) |
| `docker-compose.migrate-minio.yml` | `deploy/minio-migration/compose.yml` together with `docker-compose.advanced.yml` |

Both files mount the same `printstash` volume, so data is found as long as the
Compose project name (normally the directory name) stays the same; coming from
the five older volumes, first follow [one data volume](#0140-one-data-volume).
Stop the old stack
with `docker compose -f <old file> down` (never `down -v`) before starting the
new one. Moving from two containers to the single container, run
`docker compose up -d --remove-orphans` so the old `frontend` and `api` containers
release port 3000. Custom settings move from `services.api.environment` and
`services.frontend.environment` to `services.printstash.environment`, and logs
come from `docker compose logs printstash`.

## 0.13.0 notes

Start with the [0.13.0 release and migration guide](./docs/0.13.0-release-guide.md)
for a guided path through backup, compatibility boot, validation, new feature
setup, and rollback. The notes below are the detailed storage and database
contract for that process.

- The database migration is additive. It preserves legacy mounted External
  Library rows as `mounted`, adds remote connection/source metadata, durable
  discovery cursors and tombstones, source verification timestamps, and the GC
  plan tables. No migration copies, renames, uploads, or deletes Artifact bytes.
- Before starting 0.13.0, record and mount the exact local data, thumbnail, and
  external-library roots used by the old installation. For S3-compatible
  storage, preserve the existing bucket, endpoint, credentials, and data-root
  namespace. Do not point the upgraded application at an empty replacement.
- PrintStash now binds managed roots to durable installation identities. A
  missing or mismatched root enters read-only recovery: startup does not create
  the absent mount, scan it as empty, mark indexed files missing, or delete
  storage bytes. An administrator must verify the exact mount and explicitly
  enroll or re-enroll an eligible legacy root in Settings before writes resume.
- Existing local backup archives and backup-S3 objects are left in place.
  Validated archives without an ownership record require explicit adoption in
  Settings before restore or deletion. S3 discovery checks both the historical
  `nexus3d-backups/` prefix and the current `printstash-backups/` prefix; new
  archives are written only to `printstash-backups/`.
- When multiple locations contain the same backup id, Settings identifies each
  exact source independently. Review its bucket/namespace, prefix, key, size,
  digest, and provider identity before adoption, restore, or deletion.
- Keep the previous image, database, secrets key, and complete storage snapshot
  for the rollback window. After upgrade, verify a new upload and scan, Artifact
  download, trash/restore/permanent-purge behavior, and backup
  create/verify/download/restore against the configured storage provider.
- Scheduled retention no longer crosses directly from expiry to hard deletion.
  It creates a bounded GC preview. Automatic physical deletion requires exact
  administrator approval, Verified active storage, a fully verified backup no
  more than 24 hours old on an independent S3 provider, and the quarantine
  configured by `VAULT_GC_QUARANTINE_DAYS` (seven days by default).

### Database and application migration

Before upgrading, run and retain a pre-upgrade database backup plus a storage
snapshot. The supported application startup runs the Alembic chain. Do not edit
the new migrations or generate an alternative schema by hand.

After startup, verify:

1. Every pre-0.13 External Library is shown as a mounted source with the same
   root, collection mode, schedule and linked Artifacts.
2. Legacy linked files have no fabricated remote connection or source key.
   Their source key is populated only by a successful mounted scan.
3. The Storage provider has the same provider identity and namespace as before.
4. `GET /api/v1/admin/gc` returns no active plan on an installation that had no
   pre-existing 0.13 plan.
5. A Trash restore works before reviewing any expired candidates.

Do not downgrade the upgraded database in place. Rollback means stopping the
new image and restoring the database, secrets key and all managed storage from
the same pre-upgrade snapshot.

### Existing storage: safe upgrade path

The storage providers available before 0.13.0 remain supported: local filesystem
and generic S3-compatible storage. Upgrading does not require copying, renaming,
or re-uploading managed objects. Do not switch provider presets during the first
upgrade boot; first prove the existing configuration and bytes in place.

1. Stop all writers and preserve the database, secrets key, and storage bytes as
   one rollback set.
2. Keep the previous storage configuration unchanged:
   - **Local:** retain the exact `VAULT_DATA_DIR` and `VAULT_THUMB_DIR` mounts.
     An empty replacement mount is not the old storage, even when it uses the
     same container path.
   - **S3-compatible:** retain `VAULT_STORAGE_BACKEND=s3` and the existing
     `VAULT_S3_BUCKET`, endpoint, region, access key, and secret key. Leave the
     new typed-provider fields unset for this first boot. The historical
     `vault-data/` object prefix is pinned during the database upgrade; existing
     keys are neither moved nor rewritten.
3. Start 0.13.0 normally. If Settings reports read-only recovery, stop there:
   restore the exact missing mount, bucket, endpoint, or credentials. Do not
   point PrintStash at an empty location to clear the warning. When the original
   local root is present but has no identity marker, use the explicit enrollment
   action in Settings after verifying the displayed path and evidence.
4. Download at least one pre-upgrade Artifact and thumbnail, then upload and
   download one new Artifact. Confirm that both old and new content are present
   before enabling scheduled writers or destructive maintenance.
5. Moving an existing S3 installation to the typed `s3` provider is optional.
   Do it only after the compatibility boot is validated, using the same bucket,
   endpoint, credentials, and root `vault-data`. This changes configuration,
   not object locations; no storage copy should be performed.

The optional provider adoption is equivalent configuration only. The bucket,
endpoint, region, addressing style and `vault-data` root must still resolve to
the same object namespace. PrintStash does not provide a general in-place byte
mover between providers in this release.

### Add a remote Library source

Remote Library sources are new catalog views, not a migration of managed Vault
storage. After the existing installation passes the compatibility boot:

1. Open **Settings > Library sources**.
2. Create and probe an encrypted S3, WebDAV or SFTP connection.
3. Add a source with an optional prefix and run a manual scan.
4. Compare a downloaded linked Artifact's SHA-256 with the source.
5. Keep the source read-only until the full validation checklist passes. Remote
   write-back remains disabled by design.

WebDAV and SFTP require the full image. The lite image cannot activate their
OpenDAL/SSH adapters. See [Library sources](./docs/library-sources.md).

Cloudflare R2, Backblaze B2, Wasabi, self-hosted S3, Nextcloud, WebDAV, and SFTP
presets are new in 0.13.0. An existing generic S3 installation does not need to
select a vendor preset merely because its bucket is hosted by that vendor.

## 0.12.1 notes

This patch has no database migrations or configuration changes. API images now
isolate legacy or operator-supplied `uv run` commands from the root-owned build
cache so unprivileged startup cannot fail on its permissions.

## 0.12.0 notes

- Existing bcrypt password hashes remain valid. A successful login verifies
  the legacy hash and replaces it with Argon2; no offline password migration is
  required.
- PostgreSQL URLs using `postgres://`, `postgresql://`, or the legacy
  `postgresql+psycopg2://` form are normalized to the Psycopg 3 dialect.
  Custom images or scripts that import `psycopg2` or `asyncpg` directly must be
  updated to `psycopg`.
- `aiosqlite` is no longer installed by default. Local development that
  explicitly creates an async SQLite engine must install `--extra async-db`.
- The default `printstash-api` image remains the full image. The light Compose
  file now pulls `printstash-api-lite`, which omits browser-assisted imports and
  STEP tessellation while retaining normal mesh thumbnails.
- Compose-managed MinIO moved to the transitional migration file. If the
  installation owns a `printstash_minio` volume, follow
  [the MinIO migration guide](./docs/minio-migration.md) before changing storage
  settings. The helper does not delete the source and will be removed in 1.0.
- Pending/running import jobs left by a restart are marked failed/retryable.
  Completed and partial states now reflect outputs verified after commit.
- Database/API changes are additive. The new import-job fields are applied by
  the normal startup migration path.

## Before upgrading

- Record the currently deployed image tag and Compose project name.
- Create and download a fresh PrintStash backup.
- If using SQLite, separately preserve the database volume/file and secrets
  key. If using S3-compatible storage, preserve its credentials and bucket.
- Stop slicer hooks, scheduled imports, and other writers during the upgrade.
- Read the target version's changelog entry and its known limitations.

## Docker Compose

The API image runs database migrations before serving requests. Do not add a
manual Alembic command or override the image entrypoint.

```bash
docker compose pull
docker compose up -d --wait
docker compose ps
curl -fsS http://localhost:3000/api/v1/health
```

For the advanced deployment, add `-f docker-compose.advanced.yml` to each
command. If building locally, uncomment its `build:` blocks and run:

```bash
docker compose -f docker-compose.advanced.yml up -d --build --wait
```

Published release images are:

- `ghcr.io/xiao-villamor/printstash-api:<version>` (browser + STEP)
- `ghcr.io/xiao-villamor/printstash-api-lite:<version>` (compact core)
- `ghcr.io/xiao-villamor/printstash-frontend:<version>`

Pin `PRINTSTASH_VERSION` in `.env` for reproducible deployments.

## Local development

```bash
cd backend
uv sync --extra dev --extra full
uv run alembic upgrade head
```

Add `--extra async-db` only when exercising SQLite through
`create_async_engine`.

## Validation after upgrade

- Sign in and confirm setup/users, models, collections, tags, and statistics.
- Upload a mesh and verify its authenticated WebP thumbnail appears without a
  manual reload.
- Upload/import representative G-code and archive inputs; wait for Task Center
  to report a durable terminal state.
- Open authenticated health details and verify the image capabilities match
  the selected full/lite variant.
- For PostgreSQL or S3-compatible deployments, verify database/storage health
  and download representative Artifacts and thumbnails.
- PrintStash no longer creates S3 buckets or changes bucket lifecycle policies.
  Provision the data bucket before startup. Existing
  `VAULT_S3_LIFECYCLE_*` settings are ignored and may be removed; application
  credentials no longer need `s3:CreateBucket` or
  `s3:PutLifecycleConfiguration`. Read access to lifecycle configuration is
  still used to warn about rules that could expire managed objects.
- If migrating MinIO, run Vault Maintenance/audit after switching to SeaweedFS
  and keep the source volume for the rollback window.

## Rollback

Stop the upgraded containers before rollback. Restore the pre-upgrade database,
files/object storage, thumbnails, and secrets key together, then start the
previous image tag. Schema downgrades against live upgraded data are not the
supported rollback path.

For recovery details, see
[Disaster recovery](./docs/disaster-recovery.md).

### Native memory profiles

Local model residency now shares a separate file-lock ledger across the API and
worker. The default `VAULT_EMBEDDING_MEMORY_BUDGET_FRACTION=0.25` leaves
headroom beside geometry's effective 0.5 allocation. The combined fractions must
be below 1. Unknown physical memory refuses local model admission. Set
`VAULT_EMBEDDING_RESIDENT_WORKERS` (default 1, maximum 2) and
`VAULT_EMBEDDING_WORKER_MEMORY_MB` (default 4096, minimum 512; before 0.15 the
default was 1024) for the models you install. It is a ceiling capped by the
model partition, so an 8 GiB host gives a worker 2 GiB; a model whose mappings
exceed the ceiling fails with a memory error.

Stop all API and worker processes before changing memory partitions or model
residency settings, then restart all with the same profile and shared local data
root. Mixed profiles during a rolling restart do not provide a common physical
memory bound. An idle cached model may retire under residency pressure and
reload on its next request.
