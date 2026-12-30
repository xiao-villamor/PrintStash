# Running tests

[Test design](../../create-tests/references/testing.md) decides what to test. This
reference covers choosing the scope, what CI runs, known failures, and the floors.
The [commands](../SKILL.md#run-the-selected-lanes) are in the skill.

## Choose the smallest useful test scope

The pull request runs every ordinary suite on its own machines, and the
development host is shared. Locally, prove only what you changed:

| Change | Run before pushing |
| --- | --- |
| Documentation or guidance | Nothing. `Repository checks` reads links and references |
| Wording or a constant | The test files that name the old value (`git grep -l`) |
| Behavior | The new and changed test files, and the files that name a changed symbol |

Pass test files, not directories, one command at a time. Lint and type-check
only the package you changed. A check slowed by a busy host is CI's to finish:
stop it, push, and read the result there. Widen the local run when CI fails in a
way that needs it, or when the user asks.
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

Pass one file or a few to a backend lane without `-n`. The lane then runs in one
process or a few workers, and leaves the other cores to the sessions beside yours.
`-n auto` on a direct `pytest` call does the same.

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

These expansions follow a changed contract, not a changed sentence.

Always verify `PR gate` on the final commit. Reserve local full suites for an
explicit request, unavailable CI, release validation, or work on the suite or
coverage floors.

## Check that the tests would notice

When a change touches access, file safety, money or a limit, run the
[mutation command](../../../../CONTRIBUTING.md#tests-that-let-a-bug-through) of
its side, backend or frontend, on the one module changed, with the test files that own it. Read each survivor:

- It changes a result, a refusal or a row: add the missing assertion, then
  rerun. First check that a test you did not name already covers it.
- It rewords an internal message or behaves the same: leave it.

There is no score to reach. Stop when no survivor changes what a caller sees.

## What a pull request runs

`RULES` in [`scripts/ci_selection.py`](../../../../scripts/ci_selection.py) maps every
tracked path to the jobs that can read it. The first matching rule decides, and a path
without a rule runs everything. A merge group and a manual run always run everything.
A push to `main` runs everything except the jobs its own pull request already passed on
the same tree, which [`scripts/ci_proven.py`](../../../../scripts/ci_proven.py) finds.
Updating the branch with `main` before the squash is what makes the trees equal.
A new push to a pull request also leaves out the jobs an earlier run of it passed, when
`RULES` says they read none of the files that differ. A skipped job in a green run is
one of those: the `select` job names the run that proved it. To see
what a change selects:

```bash
python3 scripts/ci_selection.py --explain backend/app/main.py docs/roadmap.md
```

A pull request into another branch than `main` runs everything too.

Add a rule with each new top-level path. `backend/tests/repo/test_ci_selection.py` fails
on an unmapped path. It also follows imports and named paths from the files each job
starts from, and fails when a change to one of them would leave the job out. Add the new
starting files of a job to its `READERS`.

`BACKEND_SUITES` in `scripts/ci_selection.py` owns the ordinary backend paths for
both PR and Deep CI. Balance the suites by measured job time and keep the longest first. Keep their names in
`deep-ci.yml`, which also declares the resource-specific partitions.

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

Prefer the failing file or partition for diagnosis. `coverage` runs the same
tests as `full` and then the floors, so one of the two is enough. Never report a
partial or interrupted run as complete.

## A test that fails only in a lane

Same test, green alone and red in the suite, means shared state: a module-level
cache, an `_overlay` key a previous test left set, a monkeypatch that outlived
its test, or ordering against another test's rows. Re-run it alone, then re-run
the lane. If it does not reproduce, report the flake with the test name.

## When the API campaign fails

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

When a test disagrees with the implementation, read the requirement before
changing either one.

## Coverage: regression floors

Use this section when CI reports a floor failure, the task changes a floor, or an
audit needs a report. The gates run in a manually dispatched Deep CI. An ordinary
change uses its behavior matrix and affected tests.

| Suite | Command | Report | Floors |
| --- | --- | --- | --- |
| Backend | `cd backend && ./scripts/test.sh coverage` | `backend/.coverage-html/index.html` | `backend/tests/repo/test_coverage_floors.py`: the aggregate, one per module, and a capped list of pinned modules |
| `printstash-core` | `cd backend/packages/printstash-core && ./scripts/test.sh coverage` | `.coverage-html/index.html` | its own `tests/repo/test_coverage_floors.py`, higher, with no pins |
| Frontend app and packages | `cd frontend && pnpm coverage` | `frontend/coverage/index.html` | `frontend/scripts/coverage-gate.mjs`: one per area |

Add test paths to the backend command to see their own contribution. Branch
coverage is on in every suite. In the terminal, `1234, 1240-1243` are uncovered
statements, and `146->136` is a branch that was never taken: it needs a test that
makes the other path happen. Playwright is invisible to all three gates, so a low
number on `src/pages/**` does not mean untested.

- **Below a floor** → a behaviour lost its test. Restore it. Lowering a floor
  needs a sentence in the PR that names the behaviour deliberately given up.
- **Above it by more than its slack** → a maintenance notice, not a failure.
- **A pinned module you touch** → clearing its debt is in scope. Adding a pin is
  not.
- **A pinned module split into a package** → its pin moves to the package and
  still counts once against the cap. Every file of the package clears the module
  floor, or `PACKAGE_FILE_FLOORS` lists it with a measured floor, rounded down.

`MAX_CONJUNCTION_NAMES` in `frontend/tests/repo/suite-hygiene.test.ts` may only
fall. When it trips, split the test whose name joins two behaviours.

When you report coverage, name the files that cannot execute in the harness, such
as `stl-viewer`, `gcode-viewer`, `pdf-viewer` and the lazy route table.
`/* istanbul ignore */` or `# pragma: no cover` needs a sentence in the PR saying
what makes the code unreachable from a test.

## After a merge

1. **Stubs at renamed seams** — a stub patching a function the base branch
   renamed still passes and asserts nothing. Check every `monkeypatch.setattr`
   and `vi.spyOn` target in the conflicted files against the production call site.
2. **Tests at old paths** — move each into its tier directory; `tests/repo/`
   enforces the mirror.
3. **Conflicts resolved by porting** — when both sides changed a test file, the
   behaviours from both sides survive. `--ours`/`--theirs` deletes coverage.
4. **Comments the merge made false** — check claims about unreachable guards.

## Reporting a run

Give the exact command and result of each lane, for example
`./scripts/test.sh fast tests/unit/core -q` — 214 passed. If a lane was not run,
say which and why. If something is still red, quote it.
