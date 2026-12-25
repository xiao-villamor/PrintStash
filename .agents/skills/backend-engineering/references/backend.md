# Backend

For a new or changed query shape, follow [database performance and scale tests](database-performance.md).

FastAPI + SQLModel + Alembic under `backend/app/`. Capability owners and allowed
dependencies are summarized in the architecture map below and enforced by
`backend/tests/repo/test_forbidden_imports.py`.
Domain language in `CONTEXT.md` is binding — read it before touching
library/trash/storage code.

## Architecture map

- `api/v1/` — routers. Thin: no Model→response hand-mapping (that's
  `modules/library/model_views`), no business logic.
- `modules/` — capabilities own their commands, reads and adapters:
  - `ingestion.persist_artifact` — the ONLY artifact-persistence path
    (reserve the version and space, publish bytes, then record the File and
    Metadata). Derivative sources discover the committed Artifact.
  - `model_views` — the ONLY Model→response composition.
  - `inbox` + `staging_leases` — Pending Import state transitions and durable
    staging ownership; see [capture.md](../../capture-engineering/references/capture.md).
  - `provenance` + `source_covers` — Model Source snapshots, overrides, and
    cover lifecycle; portable capture contracts live in `printstash-core`.
  - `trash` — full trash lifecycle incl. hourly GC.
  - `storage_backend` / `storage` — StorageBackend seam (see
    [storage transports](storage-transports.md) for provider capabilities); callers
    use storage keys and `local_path()`, never branch on backend type.
  - `printer_provider` + per-provider modules — see
    [providers.md](providers.md).
- `db/scopes.py` — `live()` / `trashed()` predicates. Hand-written
  `deleted_at.is_(None)` is a bug.
- `bootstrap/` constructs and closes dependencies; `runtime/` owns maintenance
  admission, the job engines and event transports. Background work is a Job of
  a definition declared by its owner; see
  [background-work.md](background-work.md). Event publication accepts message
  sinks, not WebSockets.
- Shared business lives in `printstash-core` behind operation-specific ports;
  product adapters own authorization and SQL transactions. Core has no ORM,
  framework or external-service dependencies.
- Heavy mesh dependencies stay lazy-loaded (`CONTRIBUTING.md` boundary).

## Configuration

`backend/app/core/config.py` `Settings` is the source of truth for every env
var; prefix is `VAULT_` (e.g. `VAULT_DB_URL`, `VAULT_DATA_DIR`). Add new
settings there with a safe local-first default; document user-facing ones in
the in-repository README/docs.

Every app-owned path is a child of `VAULT_DATA_ROOT` (`/data`, one volume):
a new directory setting joins `DATA_ROOT_LAYOUT` rather than taking its own
absolute default. A file that will be published into storage is written under
`settings.staging_dir` (never `tempfile`'s system temp dir) and handed over with
`move_in` / `publish_file(move=True)`: on the library's mount that is a hard
link, not a copy. If the public site also needs an update, identify
the separate `printstash-landing` change without widening scope implicitly.
A new user-facing setting goes into `docker-compose.advanced.yml` and
`docs/deployment.md`. Images, Compose files and new runtime dependencies follow
[distribution and packaging](distribution.md).

## Migrations

Follow [Database](database.md#the-regular-workflow-changing-the-schema). The files
live in `backend/alembic/versions/`, named `<rev>_snake_description.py`. A data
backfill lives in the migration when correctness depends on it. Prove the upgrade
with real data: previous-release database → `alembic upgrade head` → app boots.

## Testing expectations

[create-tests](../../create-tests/SKILL.md) owns the tiers and the matrix, and
[run-tests](../../run-tests/SKILL.md) owns the lanes and the CI gates. For a
data-integrity or security fix, write the failing test first.

### Printer emulators (standalone)

The HTTP-transport emulators are runnable standalone for manual testing (check
each file's docstring for its exact flags — they differ per provider):

```bash
cd backend
uv run python -m tests.fakes.mock_printer   --port 7125 --print-seconds 5   # Moonraker + Spoolman
uv run python -m tests.fakes.mock_prusalink --port 8080 --auth-mode api_key --api-key secret
uv run python -m tests.fakes.mock_octoprint --port 5000 --print-seconds 5
```

The Bambu and Centauri fakes run in-process. They are test helpers, not
standalone CLIs.

## API changes

- API-first: the web UI uses the same `/api/v1` API available to scripts.
- Additive changes preferred; never silently change response shapes — note
  schema/API changes in the PR template's Notes section and changelog.
- Capability-style discovery over hard errors (see provider
  `as_api_dict()` pattern) when a feature isn't uniformly available.

## Security rules

- Policy: `SECURITY.md`. Never sign tokens with the published default JWT
  secret (guarded in code + `test_jwt_secret.py`).
- Outbound fetches go through the SSRF guard (`browser_fetch`/import
  resolvers pin the validated address).
- Secrets are redacted in audit diffs (`modules/administration/audit`) and never returned
  by diagnostics endpoints — keep new fields on that path.
- Login/refresh are rate-limited; don't add unauthenticated endpoints beyond
  health/setup.
