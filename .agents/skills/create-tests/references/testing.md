# Test design

This policy applies to every new, edited or deleted test, a one-line assertion
change included. Read [the coverage matrix](#the-coverage-matrix--mandatory-for-every-feature)
and [the tier policy](#tier-policy) before planning, and
[inside a test file](#inside-a-test-file) before writing. Then read the reference
for the runtime:

| Writing in | Read |
| --- | --- |
| `backend/tests/**` or `backend/packages/printstash-core/tests/**` (pytest) | [tests/backend.md](tests/backend.md) |
| `frontend/src/**/__tests__/**` or `frontend/packages/*/src/__tests__/**` (vitest) | [tests/frontend.md](tests/frontend.md) |
| `frontend/tests/e2e-real/**` or `frontend/tests/e2e/**` (Playwright) | [tests/playwright.md](tests/playwright.md) |
| Any arrange step, builder, or production entity | [tests/fixtures.md](tests/fixtures.md) |
| A new or changed query shape | [database performance and scale tests](../../backend-engineering/references/database-performance.md) |

## How much to test

For every production change cover **every happy path, every edge case and every
error path**, with one test per behaviour. Choose the count by covering the
scenarios and the tier per scenario. Sweep these classes so none is silently
skipped:

- **Boundaries** — min/max, off-by-one, size limits (`body_limit`, mesh
  limits, pagination `limit`/`offset`)
- **Empty / null / missing** — required field absent, optional omitted, empty
  collection, model with no files
- **Duplicates / idempotency** — same bytes uploaded twice (content-hash
  dedupe), delete-twice, replayed job, unique-constraint collision
- **Ordering / concurrency** — worker-thread writes racing reads, out-of-order
  provider events, GC running mid-operation
- **Auth / permission** — unauthenticated, wrong scope (`read`/`write`/`admin`),
  non-superuser, collection/printer RBAC role too low, share-link visibility
- **Live vs trashed** — every read over Models/Files respects
  `scopes.live()`; trashed rows are invisible, restorable, and GC'd on schedule
- **Malformed input** — wrong type, oversized, unparseable G-code/3MF, bad URL
  (SSRF guard), hostile filename
- **Downstream failure** — printer/provider times out, rejects a command,
  returns a malformed payload; notification target 5xx
- **Partial failure / rollback** — multi-step write fails midway (file row
  without metadata, thumbnail failing after persist); atomicity holds
- **Storage backend** — behaviour is identical through `StorageBackend`
  (local default; S3 branch when the change touches storage keys)
- **SQLite and PostgreSQL** — dialect-sensitive SQL (`postgres` marker) when
  the change adds a query, index, or migration
- **Scale** — a read that grows with the library runs as many statements, and
  binds as many parameters, at ten times the size. Register a
  collection-scoped listing in `tests/_library_reads.py`, which puts it under
  `tests/repo/test_read_scaling.py` (every PR) and the `scale` lane's budgets at
  25,000 collections and 100,000 Models (Deep CI). Build big libraries with
  `tests.factories.library_scale.build_library_at_scale`

### The coverage matrix — mandatory for every feature

Before writing tests for **any** feature, bug fix, or module, enumerate the
behaviours as a coverage matrix.

- **One row per observable behaviour**, which is also one test function / one
  `it`. A row whose name needs "and" is two rows. No backend test name may
  contain `_and_` (`backend/tests/repo/test_test_hygiene.py`), and the frontend
  count of such names may only fall. Where the "and" belongs to a production
  symbol (`_download_and_collect`), the `class Test…` group carries the unit's
  name and the test names the behaviour.
- **Derive expected outcomes from requirements**: the issue, `CONTEXT.md`,
  `docs/provider-support.md`, and the PR summary. Walk code paths to discover
  cases, then set their outcomes from intent. The one exception is
  [pre-refactor characterization](../SKILL.md#characterize-behavior-before-a-refactor).
- **No blank cells.** A behaviour with no test is `❌ missing`, not omitted.

Use these exact columns:

| # | Behaviour (test name) | Category | Precondition / input | Observable outcome asserted | Tier | Status |
|---|----------------------|----------|----------------------|-----------------------------|------|--------|
| 1 | persists the file row with its metadata in one commit | Happy | staged STL, well-formed meta | `File` + `Metadata` rows exist; returned row has id | Integration | ✅ `integration/modules/ingestion/ingestion/test_ingestion_atomicity.py::TestPersistArtifact::test_persists_a_file_row_with_its_metadata_in_one_commit` |
| 2 | accepts a model name at the length limit | Edge | name = MAX chars | 201; row persisted untruncated | Integration | ❌ missing |
| 3 | denies a `read`-scope token | Error | token scope `read` | 403; no row written | Integration | ❌ missing |
| 4 | surfaces a provider upload rejection | Error | emulator started with `reject_commands=True` | `ProviderError`; job state `failed` | Contract | ❌ missing |

- **Category** — `Happy` / `Edge` / `Error`.
- **Precondition / input** — the state and input. For a parametrized test, the
  list of cases.
- **Observable outcome asserted** — a DB row, an HTTP status and body, a
  returned value, a stored file, a request the emulator's `Recorder` received.
  "Method X was called" is not an outcome: rewrite or drop the row.
- **Tier** — `Unit` / `Integration` / `Contract` / `E2E` / `Frontend unit` /
  `Playwright`, from the tier policy below.
- **Status** — exactly one of `✅ <tier dir>/<file>::<test>`, `❌ missing`, or
  `⏭️ N/A — <reason>`.

Make two passes. **Plan** the matrix before the tests, with every Status
`❌ missing`. **Assess** every row after writing. Done means zero unexplained
`❌`. Put the completed matrix in your response and in the PR description.

To audit an existing suite, build the same matrix from requirements and fill
Status by reading the current tests. The `❌` rows are the deliverable.

A coverage report finds rows you forgot. It cannot supply an expected outcome or
prove that anything was asserted. For an uncovered line or partial branch, ask
which input would reach it and add **that** behaviour as a row.
[Coverage floors](../../run-tests/references/running-tests.md#coverage-regression-floors)
owns the commands, the reports and the gates. Playwright moves no coverage
number, so on a UI feature the matrix is the only evidence.

## Never make the test environment easier than production

**When a test fails because production is strict, fix the code or fix the fixture.
Never loosen the environment.** The suite once ran with `foreign_keys` off and hid
a 500 in a real installation. A hardcoded `owner_user_id=7` is a row that cannot
exist: build it with `tests/factories/`.

**A deliberate difference is a named, asserted difference.** `journal_mode` is
`memory` because an in-memory database cannot use WAL.
`backend/tests/repo/test_db_parity.py` pins every pragma that can match, and the
behaviour it buys. A constraint may be suspended for teardown, never for a test
body.

**A test that configures process-wide state has to put it back.** The engine,
session factory, storage backend and rate limiters have autouse fixtures in
`tests/conftest.py`.

### New external infrastructure ships with its test infrastructure

When a change makes the product talk to a new external system, the same change
adds the way that system is tested for real:

1. **A real instance, started by the suite.** Add it to
   `backend/tests/containers.py`: image pinned by digest, its own readiness
   check, started lazily and stopped once at session end. That file is the only
   definition (`tests/repo/test_service_images.py`).
2. **A resource marker and a tier directory**, so the subset is selectable.
3. **Contract tests against the real thing**, in `tests/contract/`, for what the
   wire protocol decides: conditional writes, version ids, auth failures,
   partial reads. A fake you wrote cannot disagree with your assumptions.
4. **Fixtures and factories** for its rows and its credentials.

A swappable seam (`StorageBackend`, `SessionFactory`, `JobEngine`) still gets its
local default tested everywhere. The container covers the provider-specific half.

### Never skip. A skip is not a pass

`tests/repo/test_test_hygiene.py::TestSkips` rejects `pytest.skip`, `skipif`,
`xfail` and `mark.skip`.

- **A missing resource is an error.** No Docker stops a run that selected
  container tests, with a message naming the prerequisite. A missing committed
  fixture raises at import (`tests.paths.require_fixtures()`).
- **A case that does not apply is not generated.** Filter the parametrize list.
- **A subset is a lane**: a marker deselected by name (`postgres`, `s3`, `slow`,
  `coverage_gate`), which runs somewhere else.

A test you cannot make pass is a `❌` row in the matrix.

## Tier Policy

The default tier is **integration**. `db_session` and `client` run a real SQLite
engine with the production pragmas, real routers and real services, with a table
wipe between tests. Only egress boundaries are stood in for.

### The tiers

| Tier | Where | What is real | What is stood in for | Lane |
| --- | --- | --- | --- | --- |
| **Unit** | `backend/tests/unit/<app path>/`, `printstash-core/tests/<pkg path>/` | the function | nothing | `fast` |
| **Integration** *(default)* | `backend/tests/integration/<app path>/` | SQLite, routers, services, storage backend, RBAC; real fixture files | outbound HTTP (`get_http_client`), provider transports | `fast` (minus `slow`/`postgres`/`s3`-marked subsets) |
| **Contract** | `backend/tests/contract/<app path>/` | our client against a contract-enforcing fake over a real loopback socket (emulators, Bambu MQTT/FTPS, OIDC) | nothing | `contract` |
| **E2E** | `backend/tests/e2e/` | the whole app via `httpx.ASGITransport` + fakes | nothing (`is_public_ip` relaxed for loopback) | `e2e` |
| **Frontend unit** | `frontend/src/<path>/__tests__/<module>.test.ts(x)` | component/hook + real collaborators (query hooks, api client, router, auth context) | `fetch` via `vi.stubGlobal`, or `QueryApiProvider` stubs | `pnpm test` |
| **Playwright real** | `frontend/tests/e2e-real/<feature>.spec.ts` | browser + Vite + real uvicorn + throwaway SQLite (+ mock printer) | nothing | `pnpm test:e2e:real` |
| **Playwright mock-API** | `frontend/tests/e2e/` | browser + Vite | the API (`mock-api.ts`) | `pnpm test:e2e` |

A directory is a tier. **Resource markers** (`postgres`, `s3`, `slow`) gate
subsets within one. [Real services](tests/backend.md#real-services-postgres-s3)
says how a test reaches PostgreSQL and SeaweedFS.

### Category → tier: the default mapping

| Category | Default tier |
| --- | --- |
| **Happy** | **Integration** (Contract when the behaviour *is* the wire protocol; E2E once, for the headline flow) |
| **Edge** | **Integration**: boundaries, duplicates, visibility and RBAC only mean something against real rows and constraints |
| **Error — contract** (401/403/404/409/422, `IntegrityError`, trashed row invisible, quota exceeded) | **Integration**: the app raises these itself |
| **Error — dependency misbehaving on cue** (timeout, malformed provider JSON, raise-once-then-succeed, disk full mid-write) | **Unit**, or **Integration with only the egress patched** |
| **Error — real fake fault** (wrong access code, rejected command, flaky webhook, `PrintSim` → `ERROR`) | **Contract** via the fake's fault flag |

"It was easier to mock" never moves a Happy or Edge row down a tier. "It's hard
to reproduce for real" is the only reason an Error row moves to a patched test,
and then only the fault is patched, not the DB.

### When integration (or deeper) tests are MANDATORY

- **Every router endpoint** — the full request→response cycle through
  `TestClient`: auth scope, RBAC, validation, response shape, DB side effect.
- **Every service that writes the DB** — transactions, multi-table writes,
  cascades, constraint violations.
- **Every query over a soft-deletable table** — a trashed row is invisible
  through the read path (`scopes.live()`), and visible through
  `scopes.trashed()`.
- **Every migration** — the upgrade-path test, except for a plain nullable
  column; a `postgres`-marked case when
  the SQL is dialect-sensitive.
- **Every provider change** — the shared conformance pack picks it up;
  normalisation goes in `unit/modules/printing/`, wire-level behaviour in
  `contract/modules/printing/` against its emulator.
- **Every new feature** — one e2e test for its headline capability (backend
  `tests/e2e/`; for UI features also `frontend/tests/e2e-real/`).

Unit tests fit pure logic (parsers, hashing, URL safety, formatters), faults hard
to reproduce for real, state machines with many input combinations, and frontend
components and hooks.

### Never mock inside a contract or e2e test

A contract or e2e test exercises real wiring end to end. Reach a fault through
the fake's own flags (`reject_commands=True`, a wrong `expected_access_code`,
`PrintSim` driven to `ERROR`, the `/flaky/{key}` webhook target, `--auth-mode` on
PrusaLink), and add a flag when the fault you need has none. If making the test
fail requires replacing part of the real system, the assertion belongs in an
integration test. The e2e conftest's single monkeypatch (`is_public_ip` for
loopback) is the ceiling, not a precedent.

## Where tests live: mirror the production tree

One production module ↔ one test module, same basename, under the tier directory.
A module with more behaviour than one ~600-line file becomes a folder named after
it, split by endpoint or method group.

| Production | Test |
| --- | --- |
| `backend/app/modules/ingestion/ingestion.py` | the folder `backend/tests/integration/modules/ingestion/ingestion/` |
| `backend/app/api/v1/shipments.py` | `backend/tests/integration/api/v1/test_shipments.py` |
| `backend/app/modules/printing/moonraker.py` (wire level, emulator) | `backend/tests/contract/modules/printing/test_moonraker.py` |
| a migration in `backend/alembic/versions/` | `backend/tests/integration/db/migrations/test_<change>.py` |
| `backend/packages/printstash-core/src/printstash_core/gcode/parser.py` | `backend/packages/printstash-core/tests/gcode/test_parser.py` |
| `frontend/src/lib/auth-store.ts` | `frontend/src/lib/__tests__/auth-store.test.ts` |
| `frontend/packages/domain/src/format.ts` | `frontend/packages/domain/src/__tests__/format.test.ts`, in the package that **defines** it |
| a UI feature area (route/page) | `frontend/tests/e2e-real/<feature>.spec.ts` |

Everything that is not a mirror has one home: `backend/tests/fixtures/` (data
files), `backend/tests/fakes/` (emulators and contract fakes),
`backend/tests/repo/` and `frontend/tests/repo/` (repository invariants),
`backend/tests/e2e/` (`test_<flow>.py`). Every backend test directory is a
package (`__init__.py`).

`backend/tests/repo/test_test_hygiene.py` and
`frontend/tests/repo/suite-hygiene.test.ts` enforce the mirror. A test that cannot
be placed by this rule has no unit yet: find the unit first.

## Inside a test file

Every test file, in every runtime, has the same anatomy, top to bottom:

1. **Contract header** — module docstring (pytest) or leading block comment
   (vitest/Playwright): what this file defends and why it matters when it goes
   red.
2. **Imports**, then **module constants** — absolute instants, round numbers,
   fake credentials that are obviously fake.
3. **Local fixtures** — environment setup that two or more of its tests share.
   Single-use setup stays inline. Anything three files share moves to the nearest
   `conftest.py`, and database rows come from the
   [`make_*` fixtures](tests/fixtures.md).
4. **One group per production unit, in the production module's order** —
   `class Test<Function|Endpoint|Method>` in pytest, `describe("<unit>")` in
   vitest. No test sits at module level, and no group is ad hoc (`TestMisc`).
5. **Inside a group, tests in matrix order: Happy → Edge → Error.**

Each test body is **Arrange / Act / Assert** separated by blank lines, with no
section comments:

- **No conditionals or loops in a test body.** A loop is a parametrized test;
  a branch is two tests.
- **Assertions carry context**: `assert r.status_code == 201, r.text`;
  `expect(rows).toEqual([...])` over `toHaveLength` when the content matters.
- **The name is the matrix row**: `test_<verb phrase>` / `it("<verb phrase>")`.
- **One observable behaviour per test.** Response shape and side effect are two
  tests, and so are success and failure. The lifecycle specs of the real
  Playwright suite are the one exception.

### Parametrized tests

Parametrize only when **one behaviour** is exercised across **several inputs**
and the **assertion has the same shape for every case**: boundary sweeps, format
or dialect variants, every member of a production registry. Derive the list from
the registry, so a new member is covered the day it is added.

A case with its own assertion or a materially different arrange is its own test.
In the matrix, a parametrized test is **one row**. Every case gets a readable id
(`pytest.param(id=...)`, vitest `$label`).

### Property tests

Examples cover the inputs you thought of. When the input is written by someone
else (a file, a provider's reply, a link, a cursor) or the rule reads "always",
"never" or "reads back the same", state the rule and let the library look for a
counterexample: Hypothesis in Python, `fast-check` through
[`holds`](../../../../frontend/src/test-support/properties.ts) in TypeScript.

- Build the input from the vocabulary the code reads. Random text rarely gets
  past the first check.
- Assert a rule the code does not compute the same way: nothing raises, a value
  can be stored, an accepted path stays inside its directory.
- For a round trip, start from the value, not from its encoding. A field that is
  always dropped also reads back the same.
- Break the code by hand and see the property fail. If it passes, its inputs
  never reach the rule.
- Keep each counterexample that was a real bug as its own example test, with the
  name of what went wrong.

Use `@settings(deadline=None)`, because the shared runners are slow, and
`tmp_path_factory` instead of `tmp_path`, which lives longer than one case.

### Anti-patterns

- **Mocking the DB** — a `MagicMock` session tests nothing about `scopes`,
  cascades, or constraints.
- **Asserting on mock call arguments as the outcome** — assert the row, the
  response, the storage object, or the `Recorder` entry.
- **Hand-written `deleted_at.is_(None)` in test queries** — use
  `scopes.live()` / `scopes.trashed()`.
- **Mocking static registries** — `PROVIDERS`, `Capability`, `FileType`,
  `queryKeys`. Mock the service that reads them.
- **Order-dependent tests** — `pytest-randomly` shuffles and `xdist`
  parallelises. Fix the shared state: a singleton not reset in `_patch_engine`,
  an `_overlay` key left set, a file written outside `tmp_path`.
- **A tier violation in disguise** — a `unit/` test that takes `db_session`, or
  a `unit/`/`integration/` test that opens a socket. The guards fail it: move it
  to its tier.
- **A test that repeats the code** — an expected value computed the way
  production computes it agrees with any bug. Write the value out.
- **A limit tested only from far away** — 400 against a limit of 365 passes
  with the limit at 366. Test the last accepted value and the first refused one.
- **A tree or list of two** — inheritance over one level and a loop over one
  item hide the step that repeats. Use three levels, or a bad item in the middle.
- **A filter with nothing to filter out** — a query scoped to a user, an owner
  or live rows needs a row it must leave out, or removing the scope passes.
- **Implicit "does not raise"** — when not raising *is* the contract, assert the
  return value, the unchanged row, or `caplog` empty of errors.
- **Real secrets or access codes in fixtures** — use obviously fake values
  (`"12345678"`, `"key"`).
- **Skipping the contract fallout** — a response-shape change updates
  `tests/fixtures/openapi_contract.json` (`UPDATE_OPENAPI_CONTRACT=1`) and, for
  provider contracts, `frontend/src/generated/printer-contracts.ts`. Read the
  diff: it shows an accidental API break.

## Test data

- **Round numbers** (100, 50, 25) for calculations; **absolute instants**
  (`"2026-01-01T00:00:00Z"`) instead of `now() ± offset`.
- **Rows** come from the `make_*` fixtures, never from an inline `Model(...)` or
  a module-local helper. [Fixtures](tests/fixtures.md) has the rules.
- **Real slicer files** live in `backend/tests/fixtures/` (Orca, Prusa, Cura,
  Bambu Studio, real MK4/Ender-3 outputs). Hand-write G-code only when the header
  under test must be minimal.
- **Unique bytes per model** where content-hash dedupe applies: embed the model
  name in the G-code/STL so two uploads stay two models.

## What NOT to test

Simple getters, third-party behaviour, generated code (Alembic scaffolding,
`printer-contracts.ts`, `types/` from OpenAPI), and components that only
render data without logic.

## Validate before you report

Select and run the lanes with
[running tests](../../run-tests/references/running-tests.md), then report the
exact result of each. Paste failures verbatim.
