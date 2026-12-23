# Playwright tests

Three suites with different jobs. Policy is in [testing.md](../testing.md); this is
the runtime-specific how.

| Suite | Dir | Config | Backend | Job |
| --- | --- | --- | --- | --- |
| **Real** | `frontend/tests/e2e-real/` | `playwright.real.config.ts` | real uvicorn on a throwaway SQLite (`scripts/start-backend.sh`), Vite, standalone mock printer on `:7530` | the **one e2e test per headline UI capability** AGENTS.md requires; anything with persistence |
| **Mock-API** | `frontend/tests/e2e/` | `playwright.config.ts` | `mock-api.ts` (node `http` server) | route smoke: every page renders with no console/page errors; PWA |
| **Performance** | `frontend/tests/performance/` | `playwright.performance.config.ts` | `mock-api.ts` against a **production build** served by `vite preview` | records the timings a human compares between releases; asserts nothing that can fail on a slow machine |

A Playwright spec proves the marquee flow end to end and moves no coverage
number. The matrix's other rows live in the unit layer.

## Viewport and visual review

- The desktop default comes from `frontend/tests/playwright-desktop.ts`.
  Every Playwright configuration uses that shared device profile, including
  performance and startup runs. Set the same viewport in standalone review
  scripts; use device scale factor 1 for screenshots at the requested pixel size.
- Collapse the main navigation sidebar before ordinary visual checks or captures.
  Use the app's Toggle sidebar control and verify `aria-expanded="false"`; wait
  for the collapse to finish before measuring layout. Real-backend specs can use
  `collapseNavigationSidebar(page)` from `tests/e2e-real/util.ts`. Open it only
  when the requested scenario exercises navigation or the user asks for it.
- Mobile or tablet runs, device emulation, and specs that switch to phone/tablet
  widths require an explicit user request. Inspect the selected specs before
  running them: a desktop project can still contain a mobile viewport override.
  Choose desktop-only cases for ordinary validation.
- Additional desktop sizes may reproduce a reported layout fault. Keep the
  default desktop render as the primary review artifact and state the purpose
  of each explicit override.
- For layout changes, verify normal and expanded states, relevant tabs, loading
  and errors. Check that controls fit inside their visible panel and are not
  covered by adjacent sections or sticky chrome. A passing visibility assertion
  or an automatically scrolled click alone does not prove the layout fits.

## Real suite

- **One spec per feature area** (`models.spec.ts`, `collections.spec.ts`,
  `rbac.spec.ts`), named after the page/route it drives; each `test()` is one
  headline flow. Shared browser helpers live in `helpers.ts` (auth) and
  `util.ts` (upload/model/collection actions) — extend those, don't add a
  third helper file per spec.
- Import `test`/`expect` from `./helpers`, not `@playwright/test`. The `page`
  fixture arrives authenticated as the seeded admin (real JWT installed as the
  HttpOnly cookie + `printstash.user` in localStorage). For a second identity
  use `authBundleFor(username, password)` / `authedContext(browser, ...)`.
- **Serial on one DB** (`fullyParallel: false`, `workers: 1`); state is wiped
  per *launch*, not per test. So every name a spec writes is per-run unique
  (`` `e2e-model-${Date.now()}` ``) and the spec deletes what it created —
  otherwise the next local run fails on a duplicate, and later specs see your
  leftovers.
- Reuse `util.ts`: `uploadModel(page, name, { tag, collection })`,
  `modelCard(page, name)`, `clickModelAction(page, "Edit details" | "Share" |
  "Delete model")`, `createCollectionViaVault`. `gcodeFor(name)` / `stlFor(name)`
  embed the name so content-hash dedupe keeps uploads distinct — never upload
  identical bytes for two models.
- **Async ingestion**: poll with `await expect(async () => { ... }).toPass({
  timeout: 30_000 })`, never `waitForTimeout`. Per-test timeout is 120 s,
  `expect` 15 s — generous for real uploads; don't raise them further.
- Selectors are roles and labels (`getByRole("button", { name: "Upload",
  exact: true })`, `getByPlaceholder`, `getByRole("dialog")`). No CSS classes,
  no test-ids unless the primitive already exposes one.
- Confirm dialogs come from `components/ui/confirm-modal`: scope the click to
  `page.getByRole("dialog").getByRole("button", { name: "Delete" })`.
- Fleet specs use the standalone Moonraker + Spoolman emulator
  (`backend/tests/fakes/mock_printer.py`, started by
  `scripts/start-mock-printer.sh`). Add a printer pointed at
  `http://127.0.0.1:${PLAYWRIGHT_MOCK_PRINTER_PORT}`; it's a live printer with
  no hardware.
- A spec may be one long lifecycle (`models.spec.ts`: upload → edit → trash →
  restore → purge). That is the deliberate exception to one-behaviour-per-
  test: the lifecycle *is* the headline behaviour. Use named
  `test.step(...)` calls so the report identifies the failing phase.
- After adding a spec, add its flow to the coverage list in
  `tests/e2e-real/README.md`. Keep any manual validation records in `reports/`.

Run: `cd frontend && pnpm test:e2e:real` (needs `backend/.venv` or `uv`).

### Run the real suite beside other work

Outside CI the suite reuses any server that already answers on its ports, even one
from another checkout. Give a run its own ports:

```bash
PLAYWRIGHT_REAL_PORT=3391 PLAYWRIGHT_REAL_API_PORT=8491 \
PLAYWRIGHT_MOCK_PRINTER_PORT=7591 VAULT_BGCODE_EXECUTABLE=/bin/false \
pnpm exec playwright test tests/e2e-real/thing.spec.ts --config=playwright.real.config.ts
```

- Check that the ports are free first, or set `CI=1`, which refuses reuse and
  also turns on one retry.
- `VAULT_BGCODE_EXECUTABLE` stops the launcher from building the binary G-code
  converter with Docker. With `/bin/false`, flows that convert `.bgcode` are not
  covered: report them as not run.
- The launcher deletes `PLAYWRIGHT_REAL_DATA_DIR` before it starts. The default is
  a directory of this checkout.
- The emulator keeps its print history between specs of one launch, and the
  history sync imports it. Assert on the jobs the spec started
  (`source` is `vault`), not on a count.

## Mock-API suite

- `startMockApi(apiPort)` in `beforeAll`, `resetMockApiState()` in
  `beforeEach`, close in `afterAll`. Auth is seeded through `addInitScript`
  (token + superuser in localStorage; `/auth/me` in the mock returns the same
  user).
- Adding a page or a new API read a page depends on → add the route to
  `mock-api.ts` with a realistic fixture (shape copied from a real response),
  then sweep the page with `collectPageProblems` from `tests/e2e/_setup.ts`
  (console errors + `pageerror`).
- Feature flags the mock exposes (`setExternalLibrariesEnabled`) are the only
  branching this suite does; anything deeper belongs in vitest or the real
  suite.

Run: `cd frontend && pnpm test:e2e` (`pnpm test:e2e:bundle` runs the same
specs against the experimental bundled dev server).

## Performance suite

Run `pnpm test:perf` from `frontend/` for the production build or
`pnpm test:perf:react-compiler` for the React Compiler build. Both use
`vite preview` with a local mock API. Keep the machine idle, select free
`PERF_PORT` and `PERF_API_PORT` ports and retain three repetitions with one
worker. Assert observable behavior. Keep timing thresholds out of CI gates.

For a viewer comparison, use a fresh output directory under `reports/`.

```bash
mkdir -p ../reports
out="$(mktemp -d ../reports/viewers.XXXXXX)"
pnpm test:perf viewers.spec.ts --output="$out/results" >"$out/run.log" 2>&1
```

- Compare `VIEWER` records by asset hash, build, effective graphics backend
  and first or repeat visit. Routing disables HTTP caching. Reopening retains
  the page's modules and queries. Overlay starts from the loaded pair.
- `firstFrameMs` ends at the first observed mesh readiness or the first G-code
  extrusion draw call. Worker times include startup and message transfer.
  Downloads and parsing can overlap. Rotation and layer samples measure
  animation frame callbacks during input.
- Chromium uses SwiftShader here. Physical GPU timings and VRAM are unavailable.
  Check device loss notifications separately from heap and worker counts at
  close. `RECOVERY` records cover reopening after aborting a download.
- Use `pnpm test:mesh` for isolated device loss, fallback and disposal checks.

## CI

The PR workflow (`.github/workflows/ci.yml`) runs `pnpm test:e2e:pr` from
`frontend/`. Use `pnpm test:e2e:pr --list` to see the current `@pr-smoke`
selection. The same job runs `pnpm test:e2e:pr:journeys`, the tagged journeys of
`printing/` and `sessions/`. Tag one only by the
[risk rule](../../../../../frontend/tests/e2e-real/README.md#journeys-of-the-pr-gate).
The `browser-harness` job runs `pnpm test:e2e:harness`, without `act.spec.ts`, which
runs with the journeys. The `installations` job runs
`pnpm test:e2e:installations`, which restores backups between two installations of the
[harness](../../../../../frontend/tests/e2e-real/harness/README.md). Manual Deep CI
runs the real and mock-API suites (`.github/workflows/deep-ci.yml`).
`retries` are on in CI only; a spec that needs
the retry to pass is flaky — fix the wait, don't lean on the retry.

The performance suite runs on `workflow_dispatch` only
(`.github/workflows/tooling-experiments.yml`), which uploads its samples as an
artifact for a human to compare between releases.
