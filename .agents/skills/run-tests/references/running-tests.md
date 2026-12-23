# Running tests

[Test design](../../create-tests/references/testing.md) decides *what* to test and writes it. This reference is the other
half: running the suites, reading what they report, and closing the loop until
every gate is green for a reason you can state.

Load [test design](../../create-tests/references/testing.md) too whenever the answer turns out to be "write another
test" — which it usually does. The two are one workflow; the split is only that
this file knows about failure modes, floors and lanes, and never about matrices
or tiers.

## Choose the smallest useful test scope

For a backend change, run the new or changed tests and the existing tests for
the affected behavior locally, including the relevant integration and E2E
flows. Run lint and type checks.
Deep CI adds full backend and coverage validation when the user explicitly
requests a run.

Deep CI's backend matrix runs exhaustive, disjoint `full-ordinary` and
`full-resources` partitions of the same tests as `./scripts/test.sh full`, then
combines coverage and checks the floors. Ordinary PR CI excludes slow and
external-resource tests. Deep CI also
includes other validation beyond the backend suite. When changing test paths,
resource markers or workflow selection, verify that the partitions still cover
the full selection; `backend/tests/repo/test_ci_workflows.py` checks their
coverage and uniqueness.

For an ordinary frontend change, run the new or changed Vitest files and the
existing files that cover the affected component or flow. Use
`pnpm exec vitest run <test paths>` so a file selection stays within the app
suite; `pnpm test` runs the whole app and both workspace packages. If a shared
package changed, run that package's affected tests too.

Check `git status --short` at the repo root for unrelated edits. From
`frontend/`, preview `pnpm test:changed` with
`pnpm exec vitest list --changed --filesOnly`. A listed file can still have
every test skipped by a name filter. If `pnpm test:changed` exits 2, no
tests ran. Treat the change as unverified and run `pnpm exec vitest run
<test-file>` with a concrete path. Use explicit paths when the selection
is too broad or misses an affected test.

Expand from the first assertion according to what can break.

- For a shared contract, test the producer and affected consumers. For example,
  [Library printer filters](../../../../APP-MAP.md#first-tests-by-workflow)
  need both the component request assertion and the HTTP permission check.
  Cover allowed and denied access when identity or grants change.
- For persistence or external I/O, run the integration or provider test
  that observes the stored result or external effect.
- For worker import changes, check the graph from `frontend/` with
  `pnpm exec vitest run tests/repo/dependency-boundaries.test.ts`.
- For real navigation, reload or rendering, run the relevant browser flow,
  such as the [Library roundtrip](../../../../frontend/tests/e2e-real/README.md#library-roundtrip).

Always verify `PR gate` on the final commit. CI runs the full frontend test
gate for PRs and coverage on manual dispatch. Reserve local full suites for
an explicit request, release validation, or work on the suite or coverage floors.

## Run the selected lanes cheapest-first

Start with the affected behavior so failures are quick to locate. Avoid fixed
runtime assumptions: suite size, service startup and runner queues change.

```
# backend, affected files and flows
uv run pytest <affected test paths> -q
./scripts/test.sh fast <affected test paths> -q
uv run ruff check app/ tests/
uv run ruff format --check app/core app/db app/schemas packages/printstash-core/src
uv run pyright
```

### What a pull request runs

`RULES` in [`scripts/ci_selection.py`](../../../../scripts/ci_selection.py) maps every
tracked path to the jobs that can read it. The first matching rule decides, and a path
without a rule runs everything. A push to `main`, a merge group and a manual run always
run everything. To see what a change selects:

```bash
python3 scripts/ci_selection.py --explain backend/app/main.py docs/roadmap.md
```

A pull request into another branch than `main` runs everything too.

Add a rule with each new top-level path. `backend/tests/repo/test_ci_selection.py` fails
on an unmapped path. It also follows imports and named paths from the files each job
starts from, and fails when a change to one of them would leave the job out. Add the new
starting files of a job to its `READERS`.

`BACKEND_SUITES` in `scripts/ci_selection.py` is the backend matrix. Its rows are balanced by hand from the measured
time of each job, and `deep-ci.yml` repeats them.

Pushes to `main` share one CI group. The active run finishes and only the newest
waiting one is kept, so an intermediate commit can lack a result. Publishing needs
a green push run of its exact SHA: `gh run rerun <id>` the dropped run while no
newer `main` run is waiting.

When the user explicitly requests Deep CI, commit and push the final changes,
then use a run for that exact SHA. To start a requested run:

```bash
gh workflow run deep-ci.yml --ref <branch>
```

Check the run's `headSha` and require every backend partition and the combined
backend coverage gate to succeed before reporting the full backend gate as
passed. Report the overall Deep CI conclusion separately: its other jobs go
beyond `full`. Investigate failures, and cite base-branch evidence when a failure
predates the change; never describe that overall run as green. Keep the optional
startup benchmark and real CLIP inputs at their
defaults unless the task needs them. A queued run is not a reason to start a
duplicate local full suite. Report the run URL, SHA and conclusion separately
from focused local results.

Reserve local `full` or `coverage` for an explicit request, unavailable CI, or
diagnosing a failure that needs the full lane locally. Prefer the failing
file or partition for diagnosis. Do not run both full and coverage to establish
the same result, or claim a partial/interrupted local run completed.

```
# frontend, for the affected files and flow
pnpm exec vitest run src/lib/__tests__/thing.test.ts
pnpm lint && pnpm format:check && pnpm typecheck
pnpm exec playwright test tests/e2e/thing.spec.ts
pnpm exec playwright test tests/e2e-real/thing.spec.ts --config=playwright.real.config.ts
```

Full frontend gates (`pnpm test`, `pnpm coverage`, `pnpm test:e2e`, and
`pnpm test:e2e:real`) belong to CI, release validation, or an explicit
full-suite request. A selected Vitest run does not establish the global
coverage floors; report the focused result by its file and test count.

Two things about the boundaries:

- **`ruff format --check` runs on the CI scope, not on everything.**
  `app/core app/db app/schemas packages/printstash-core/src` — checking more
  than that locally will report "failures" CI does not have.
- **`./scripts/test.sh coverage` is a superset of `full`.** It runs the same
  tests plus `tests/repo/test_coverage_floors.py`. If `full` is green and
  `coverage` is red, the floors are what moved — not the code.

### A test that fails only in a lane

Same test, green alone and red in the suite, means shared state: a module-level
cache, an `_overlay` key a previous test left set, a monkeypatch that outlived
its test, or ordering against another test's rows. Re-run it alone, then re-run
the lane, and if it does not reproduce a second time say so plainly and note the
test name rather than declaring it fixed. A flake reported honestly is data; a
flake silently re-run until green is a lie with a green tick on it.

### When the API campaign fails

`tests/integration/main/test_api_schema.py` sends generated requests to every
published operation as an administrator, an operator, a viewer and an anonymous
caller, from one fixed seed. It runs in `PR gate`. Its failure names the
operation, the role, the broken rule and the smallest request that breaks it.

1. **Replay** it: copy the `PRINTSTASH_API_FUZZ_REQUEST='…'` line of the failure
   in front of
   `uv run pytest tests/integration/main/test_api_schema.py -k every_answer -n 0`
   in `backend/`. The request is sent alone to a fresh vault, so it needs no
   earlier step.
2. **Decide whose fault it is.** A state no installation can have is a fault of
   `tests/api_fuzz/rows.py`: correct the vault. Everything else is a defect.
3. **Write the regression** in the module that owns the operation, with
   [create-tests](../../create-tests/SKILL.md): build only the rows the request
   names through the factories, send it with the ordinary `client`, and assert
   the status and the stored state a caller should get. Watch it go red, then
   fix the defect and replay the request again.

`inconclusive` means time ran out before the operations it names: treat them as
untested and find what became slow. `LEFT_OUT` in `tests/api_fuzz/rules.py` lists
the operations no campaign sends, each with its reason.

## The recurring failures, and what each one actually is

These are the ones that cost real time in this repo. The symptom is almost never
what it looks like.

| Symptom | What it really is | Fix |
| --- | --- | --- |
| `Found multiple elements with role "button" and name "Upload"` | Tailwind's `md:` variants are not applied in jsdom, so **both** breakpoints' toolbars render at once | `screen.getAllByRole(...).at(-1)!` behind a small named helper, or scope with `within()` |
| `user.upload()` fires nothing and the rejection test sees no toast | the input's `accept` attribute filters the file out before the handler runs — `user.upload` respects it | `fireEvent.drop(el, { dataTransfer: { files: [file] } })` for the *rejection* cases; keep `user.upload` for accepted ones |
| a body assertion on an upload reads `[object FormData]` | `String(init.body)` cannot read a multipart body | capture the `FormData` at the route handler (in the fetch stub or `mock-api.ts`) and assert on `fd.get("field")` |
| second test in a file sees the first test's terminal job | task-center's terminal-job cache is **module-level** and survives the test | give each test its own job id |
| `Not implemented: navigation`, `URL.createObjectURL is not a function`, dnd-kit sensor never starts | jsdom gaps | stub in `vitest.setup.ts` — pointer capture (`setPointerCapture`/`releasePointerCapture`/`hasPointerCapture`), `URL.createObjectURL`; `window.location` needs `Object.defineProperty` |
| vitest reports `Errors 1 error` while every test passes | a promise rejected **inside** `advanceTimersByTimeAsync` with no handler yet attached | attach first: `const rejects = expect(p).rejects.toThrow(...)`, advance, then `await rejects` |
| `pytest.approx() does not support nested data structures` | `approx` is scalar/flat-sequence only | `np.testing.assert_allclose(actual, expected, atol=1e-5)` |
| a Playwright locator times out at 30s on a menu item | the visible label is not the domain term — e.g. the saved-views entry reads **"Saved views"**, not the view's name | probe once with a throwaway spec that dumps the menu's text, then fix the locator |
| a green test that asserts nothing real | the seam moved under it — e.g. `trimesh.load_mesh` → `load_scene`, so the stub patches a name nothing calls | re-read the production call site; a stub is only a stub if production still calls it |
| oxlint `anti-slop(no-module-mocking)` on a toast test | `vi.mock("sonner")` is banned | render the real `<Toaster />` via `renderApp` and assert on visible text |
| oxlint `vitest(require-mock-type-parameters)` / `require-to-throw-message` | untyped `vi.fn()`, argumentless `toThrow()` | type every mock; give `toThrow` a matcher |

**Never mechanically match the test to the code.** When a test disagrees with
the implementation, one of them is wrong and it is not always the test — but it
is also not always the code. Read the requirement. Several premises corrected
this way in one session: the sidebar tree defaults to *expanded*, `canEdit ==
isAuthenticated` in storage-config so a member *can* edit, the New-collection
button is *disabled* rather than toasting, `Checkbox` renders
`role="checkbox"` not `switch`, `formatGrams` renders `800g` not `800 g`.

## Coverage: regression floors

Use this loop when CI reports a floor failure or the task changes coverage
floors. An ordinary localized UI edit uses its behavior matrix and affected
tests locally. A manually dispatched Deep CI run supplies the full floor result.

Every floor fails when coverage falls below it. Clearing it by more than its
slack prints a maintenance notice; improvement does not fail the run.

Frontend slack is `slackFor(n) = max(0.5, 300/n)`; backend floors live in
`backend/tests/repo/test_coverage_floors.py` (aggregate + a per-module floor +
a capped debt list), frontend in `frontend/scripts/coverage-gate.mjs`.

The loop:

1. Run the coverage lane. Read any floor failure or maintenance notice.
2. **Below** → a behaviour lost its test. Find it and restore it; do not lower
   the floor. Lowering a floor needs a sentence in the PR saying which
   behaviour was deliberately given up.
3. **Cleared** → consider raising the floor in a focused maintenance change.
4. Stop when every floor holds.

Two more ratchets work the same way and may only fall, never rise:
`MAX_CONJUNCTION_NAMES` in `frontend/tests/repo/suite-hygiene.test.ts` and
backend's `test_no_test_name_joins_two_behaviours`. When one trips, the fix is
to split the test whose name has an "and" in it — including tests you did not
write.

### Finding the next gap

The report tells you *where*, never *what*:

- `frontend/coverage/coverage-summary.json` ranks files by uncovered count.
- The istanbul HTML report gives exact uncovered line ranges per file.
- Backend's terminal report lists uncovered lines and **branch arrows**
  (`96->105`) — an arrow is a path taken, not a line missed, and needs a test
  that makes the *other* branch happen.

Then hand those line ranges to [test design](../../create-tests/references/testing.md): the ranges say which code never
ran, and the matrix says which behaviour was never asserted. **They are not the
same question.** Coverage is produced by running the implementation, so it can
find matrix rows you forgot and can never supply them. Playwright is invisible
to all three gates.

## After a merge

A merge is the one time green tests lie at scale. Work through, in order:

1. **Stubs at renamed seams** — a stub patching a function the base branch
   renamed still passes and asserts nothing. Grep every `monkeypatch.setattr`
   and `vi.mock`/`vi.spyOn` target in the conflicted files against the current
   production call site.
2. **Tests reintroduced at pre-mirror paths** — the base may add a test at the
   old flat path. Move it into its tier directory; `tests/repo/` enforces the
   mirror, so this shows up as a repo-test failure rather than a merge conflict.
3. **Floors moved by somebody else's code** — coverage can *rise* from merged
   code that arrives with its own tests. Raise the floor; that is the same
   ratchet, not a merge artifact.
4. **Conflicts resolved by porting, not by choosing** — when both sides changed
   a test file, the behaviours from both sides survive, each in the tier it
   belongs to. `--ours`/`--theirs` on a test file silently deletes coverage.
5. **Comments the merge made false.** A comment explaining why a guard is
   unreachable is a claim the merge may have invalidated. Grep for the phrasing,
   not just the code.

## Structurally unreachable code — say it, don't hide it

Some code cannot execute in the harness at all: `stl-viewer` (three.js),
`gcode-viewer` (canvas), `pdf-viewer` (pdf.js worker), `router.tsx`'s lazy route
table. In this repo that is roughly 210 of the app suite's uncovered statements,
which puts the measurement ceiling near 97.6%.

State that as a number with the files named. Do **not** reach for `/* istanbul
ignore */`, a `# pragma: no cover`, or a lowered floor with no explanation —
each one converts a known limit into an invisible one. An honest ceiling written
down is what stops the next session from re-deriving it, and it is the only
thing that distinguishes "cannot be covered here" from "nobody has covered this
yet". The second one is work; the first one is a fact.

## Reporting a run

Give exact numbers, per lane, and never a number from a run you did not do:

> `./scripts/test.sh full -q` — 6093 passed
> `./scripts/test.sh coverage` — 93.65% branches, every floor held
> `pnpm test` — 1456 passed (107 files)
> `pnpm coverage` — app 80.75%/73.47%, domain 95.48%/92.63%, ui 98.78%/97.60%

"Tests pass" is not a result. If a lane was not run, say which and why; if
something is still red, quote it. A gate reported green without the run behind it
is the one failure this whole workflow cannot detect.
