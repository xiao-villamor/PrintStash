# Contributing to PrintStash

Thanks for taking a look. PrintStash is still early, so the most useful
contributions are clear bug reports, real deployment notes, printer/provider
testing, parser fixtures, and small focused PRs.

## Pull request policy

Every pull request takes maintainer time to review, whether it merges or not.
To spend that time on work the project has agreed to take on, pull requests must
follow these rules. A maintainer closes a pull request that does not, without
review.

1. **Start from an accepted issue.** A code pull request must link an issue
   that a maintainer has accepted. An issue is accepted when it has the
   `ready-for-agent`, `ready-for-human`, `help wanted` or `good first issue`
   label, or when a maintainer has agreed to the approach in the issue. Opening
   an issue and its pull request together does not count as acceptance. Typo
   and broken-link fixes in documentation are exempt.
2. **Open one pull request at a time.** Wait until your open pull request is
   merged or closed before you open another, unless a maintainer asks for more.
3. **Keep it small.** Limit a pull request to one issue and about 400 changed
   lines, excluding tests and generated files. A larger scope needs agreement
   in the issue first.
4. **Own your change.** You may use AI tools, but say so in the pull request.
   You must have read every line, run the checks below, and answer review
   questions yourself. A maintainer closes bulk, unrequested or agent-generated
   pull requests that no one has reviewed.
5. **Do not reopen closed work.** Do not reopen a closed pull request or open a
   duplicate. Comment on the issue instead.

A maintainer may block an account that repeatedly ignores this policy.

## Before You Open a PR

- Search existing issues and discussions first.
- Open an issue for behavior changes, larger features, or anything that touches
  the data model/API, and wait for a maintainer to accept it.
- Do not include secrets, printer access codes, private URLs, or real API keys in
  issues, logs, screenshots, fixtures, or tests.

## Licensing of contributions

PrintStash is licensed under the [Elastic License 2.0](LICENSE). By submitting
a contribution, you agree that it is licensed under the same terms.

## Documentation privacy

Keep audit notes, performance measurements, raw benchmark results, implementation
plans and validation records in the ignored `reports/` directory. These are
private work records even when they contain no credentials. Public `docs/`
contains maintained user guides and architecture contracts. New public documents
require an explicit entry in `.gitignore`; the repository tests reject tracked
private files, including files added with `git add -f`. Keep required test
matrices in the PR description. Review its prose for private report content too.

## Development Setup

Use Python 3.14+ with `uv` for the backend and Node.js 24 with the
`pnpm` version pinned in [frontend/package.json](frontend/package.json)
for the frontend. Use Docker with Compose for container and provider checks.

Backend:

```bash
cd backend
uv sync --extra dev

VAULT_DATA_ROOT=./_data VAULT_SETUP_MODE=trusted_network uv run uvicorn app.main:app --reload
```

Frontend:

```bash
cd frontend
pnpm install
pnpm dev
```

Open the URL Vite prints and create a local administrator account on a fresh
database. Vite proxies API requests to the backend on port 8000 by default.
Port 3000 serves the published app when the default Compose stack is running.
Use Vite to see frontend source edits.
Run `VITE_QUERY_DEVTOOLS=true pnpm dev` to show React Query Devtools.

For an existing local setup, `mise run dev` installs the project dependencies
and Chromium, checks ports 8000 and 3000, then prepares the database under
`backend/_data` and starts Uvicorn and Vite. It stops if either port is in
use. Ctrl+C shuts down the servers started by this run. To run several checkouts
side by side, `./dev_start.sh --any-port` finds two free ports and prints them.
`PRINTSTASH_API_PORT` and `PRINTSTASH_WEB_PORT` choose them.

`python3 scripts/worktree.py fix/123-spool-weight` makes a second checkout on a new
branch from `origin/main`, with both sides installed and ready for tests.

See [AGENTS.md](AGENTS.md) for repository conventions and verification guidance.

## Checks

Run the relevant checks before opening a PR:

```bash
cd backend
./scripts/test.sh fast <the tests your change affects> -q
uv run ruff check app/ tests/
uv run ruff format <files you changed>
uv run --locked python scripts/check_pyright.py
uv run --locked --extra dev --extra full --extra gpu python scripts/check_ty.py --required
```

The incremental backup drills use the same Rustic executable as the full image.
On Linux amd64 or arm64, run `scripts/install-rustic.sh "$PWD/reports/bin"`
from the repository root and `export PATH="$PWD/reports/bin:$PATH"` before
starting the tests. The installer checks the pinned release digest.

### Before a push

After committing, `python3 scripts/preflight.py` runs what most often turns a pull
request red, and only the parts your change can break: rules, ratchets, format, lint
and the tests you edited. Add `--types` for the type checks. To run it before every
push, `git config core.hooksPath .githooks`. `git push --no-verify` skips it once.

### What CI answers first

Three jobs start at once and usually finish long before the suites: the static
checks of each side, and the tests your change edits together with the
repository rules of the frontend. The complete suites run beside them and still
decide `PR gate`.

From the repository root, after committing, run the same checks with:

```bash
python3 scripts/ci_checks.py python --base origin/main
python3 scripts/ci_checks.py web
python3 scripts/ci_first_tests.py web --base origin/main
```

The checks run in parallel. Each failure prints its output and the command that
repeats it. Add a static check to the table in `scripts/ci_checks.py`, not to a job.

### Backend dependencies

Run `uv run python scripts/architecture.py` from `backend/` to check the
working tree. After committing, run
`uv run python scripts/architecture.py --base $(git merge-base origin/main HEAD)`.
The PR check rejects new private imports and new pairs of application owners
that import each other, including deferred and type-only imports. The base
commit records existing pairs. Removing one protects that direction in later PRs.

From the repository root, `mise run repo:scope origin/main HEAD` compares the
committed application trees in JSON. It counts private imports, mutual owner
pairs and the union of files selected by Pyright and required ty. To find the
remaining paths, run `mise run repo:scope -- --unselected HEAD`. These counts
describe selection. Run the checks above to see whether the code passes.

Use `mise run repo:scope -- --escapes origin/main HEAD` to see which owners
use `Any` or suppress diagnostics. Each entry counts the uses, the suppressions
and the files containing either, including Python stubs. Owners with neither
are omitted. Compare the entries to spot moves between modules even when the
application totals stay the same.

### Required ty check

CI runs Pyright and ty. The ty check covers the modules listed in
[backend/ty-required.json](backend/ty-required.json). Run the [same command](#checks)
from `backend/`. The `gpu` extra supplies the Python imports for the WebGPU
adapters. Type checking needs no GPU hardware.
Type errors, tool failures, missing paths and an empty list
fail it, and so do a coroutine nobody awaits and an argument Pydantic would
drop. Other warnings appear in the output as `warning[rule]` without failing it.
The check refuses to run under a `ty.toml`, or any `[tool.ty]` setting other than
`environment`, in `backend/` or any folder above it. Several of them, such as
`rules` and `baseline`, can silence an error without a trace. To make a ty warning
fail the check, add it to `BLOCKING_WARNINGS` in the script.

`scripts/check_pyright.py` runs Pyright and also fails when Pyright reports a
problem with its configuration or analyzes fewer files than the configuration
selects. Pyright alone exits 0 in both cases. For the core package, run
`.venv/bin/python ../../scripts/check_pyright.py --config pyproject.toml` from
`backend/packages/printstash-core/`.

Every new `.py` or `.pyi` path under `backend/app/` must belong to the
`include` list of `backend/pyrightconfig.json` or `backend/ty-required.json`.
A listed directory covers its descendants. Existing files keep each checker
that covers them, including after a rename. Register the destination and
remove obsolete entries. To compare locally after committing, run
`uv run --locked python scripts/check_type_scope.py --base $(git merge-base origin/main HEAD)`.

The same comparison fails when Pyright becomes less strict: a lower
`typeCheckingMode`, a `report*` rule below its earlier level, or
`analyzeUnannotatedFunctions`, `disableBytesTypePromotions` or
`strictParameterNoneValue` turned off. Raising the mode while exempting rules
that the earlier mode did not report passes.

The check counts uses of `Any` separately from suppressions such as
`# type: ignore`, `# pyright: ignore` and `# ty: ignore`. Neither count may grow
in `backend/app` or within any architecture owner (`app.modules.<module>` or
`app.<area>`). You can move a use within its owner. For a Git rename, the
destination owner inherits the file’s earlier counts. Inspect both revisions
with `mise run repo:scope -- --escapes origin/main HEAD`.

Give the value the type it has. Use an existing model, a
`TypedDict`, a `Protocol` or an array type. `object`, a cast or an alias for `Any`
says no more than `Any` does.

To add a module:

1. Install the dependencies CI uses with
   `uv sync --locked --extra dev --extra full`.
2. Run `uv run --locked python scripts/check_ty.py <path>` and fix every error
   and warning in the module.
3. Add its path, relative to `backend/`, to `include` in `ty-required.json`.
   A directory also covers Python files added to it later.
4. Run the `--required` command and `scripts/check_pyright.py`.

### Compare backend type checks

For an optional comparison from `backend/`, use the same Python version and
dependencies for both tools. Run each check separately so a diagnostic exit
from one tool does not skip the next check.

```bash
export UV_PYTHON=3.14
uv sync --locked --extra dev --extra full

# Files selected by pyrightconfig.json
uv run --locked pyright
uv run --locked python scripts/check_ty.py

# All application modules
uv run --locked ty check app --output-format concise
NODE_OPTIONS=--max-old-space-size=4096 uv run --locked pyright app
```

To focus on one change, pass files or directories directly, for example
`uv run --locked python scripts/check_ty.py app/modules/printing/dispatch_leases.py`.
The [selection helper](backend/scripts/check_ty.py) counts overlapping paths
once. Imports provide types, while diagnostics cover the selected files.
Missing paths, directories without Python files and unsupported Pyright
settings (`exclude`, `extends`, `ignore`, `executionEnvironments`,
`defineConstant`) stop the command with exit code 2. Once analysis starts, the helper returns ty’s exit status.
Without `--required`, the pinned version can exit 1 for warnings alone. Check
the output for tool failures before interpreting the result.

### Tests that let a bug through

Coverage says a line ran, not that a test would notice it breaking. For code
that guards access, files, money or a limit, break the module on purpose:

```bash
cd backend
uv run --with mutmut==3.10.0 python scripts/mutate.py \
  app/modules/identity/share.py -- tests/integration/modules/identity/test_share.py
```

The frontend has the same command for logic that needs no page:

```bash
cd frontend
pnpm mutate src/lib/stats-range.ts -- src/lib/__tests__/stats-range.test.ts
```

Both work in a private copy and print each edit the named tests still accept.
Add an assertion for an edit that changes what a caller sees, and ignore one
that only rewords an internal message. CI does not run them.

To choose what to test next, rank the backend by untested complexity. Download
the `backend-coverage-report` artifact of the latest Deep CI run, then run
`uv run python scripts/untested_complexity.py coverage.json` from `backend/`.

### Frontend checks

```bash
cd frontend
pnpm lint          # oxlint, then the type-aware rules
pnpm format:check  # oxfmt
pnpm typecheck     # TypeScript 7 native compiler
```

`pnpm lint` ends with `lint:types`, which needs type information and fails on a
promise nobody waits for, an `await` on something that is not a promise, and a
`switch` that misses a case. Write `void` before a promise whose function
handles its own errors. The rules are in
[`oxlint-types.json`](frontend/scripts/oxlint-types.json).

For a focused advisory check, run `pnpm lint:review src/features/library/url.ts`
from `frontend/`, replacing the path with the files under review. This uses
type information to flag discarded promises, async callbacks in synchronous
slots, unsafe assignments and missing union cases even with a default.
Review each warning in context. Keep the standard lint and type checks.

## Code comments

Express behaviour in names, types and tests. Put non-obvious decisions in
an architecture decision record (ADR) alongside the existing records on
[browser preferences](docs/adr/0001-browser-preferences.md),
[display values](docs/adr/0002-display-values.md),
[printer commands](docs/adr/0003-print-dispatch.md) and
[printer observations](docs/adr/0004-printer-observations.md).

From the repository root, inspect a tracked path, check your staged edits,
or check your committed branch against its base.

```bash
runner=(uv run --no-project --python 3.14 --with-requirements scripts/comment-requirements.txt python)
"${runner[@]}" scripts/check_comments.py --list frontend/src/lib
"${runner[@]}" scripts/check_comments.py --base HEAD --head "$(git write-tree)"
"${runner[@]}" scripts/check_comments.py --base "$(git merge-base origin/main HEAD)"
```

The repository check compares the proposed merge with its first parent.
Existing prose can stay, move within a file or disappear. New, rewritten
and duplicated comments fail the check. Git-detected renames retain the
original file's allowance. Removing a comment retires that allowance.

Keep licenses, shebangs, tool directives, required test headers, TypeScript
safety justifications and public API docs. The [checker](scripts/check_comments.py)
recognizes common forms for its listed languages. It skips generated and
vendored files and Alembic revisions. Python docstrings are strings.
Review exceptions and parser limitations when using
[the cleanup skill](.agents/skills/delete-comment/SKILL.md).

## Focused verification

From the repository root, `mise run test:first library collection filter`
prints the owner and the first test command for a
[mapped workflow](APP-MAP.md#first-tests-by-workflow). Replace the example
with action words, a symbol or a linked path. When an exact lookup fails,
combine a subject with words from its workflow description, for example
`mise run test:first chamber elegoo`. An ambiguous or unknown query
exits with status 2. Run the printed command from the root and check that
the intended case ran. The lookup excludes literal skipped suites but cannot
predict runtime conditions such as an unavailable service.

For an unmapped scenario, run `python3 scripts/first_test.py --find` with
two or more distinct descriptive words. It recognizes common English
inflections and treats File and Artifact as one term. It ranks up to five file and line references
from pytest, Vitest, Playwright and WebdriverIO. It checks test names,
paths, Python classes and literal titles of enclosing web test suites
first. An assertion can move a matching case up the list when it
mentions another search term. For equal word counts, the search shows
distinct combinations of those words before repeating one.
It fills any remaining slots using indented lines starting
with `assert`, `expect(` or `await expect(` to distinguish similar cases.
Read the assertions before choosing a test. Static discovery can miss
generated cases and cannot establish whether a test passed. Unmatched
lookups can also suggest locations on stderr while retaining exit code 2.

Run `mise run test:map` after changing the map or the lookup. The PR gate
runs this check for edits to a mapped owner or test, the map itself, its
lookup or verification scripts and shared test configuration.
It groups the mapped unit and integration targets by project. Each workflow
must produce a passing case in its named test or suite. A skip alone fails
the check. The separate critical capability manifest remains outside this run.

When jsdom repeatedly reports an unimplemented `Window.scrollTo`, run
`node scripts/vitest-compact.mjs <test file>` from `frontend/` with the usual
Vitest selectors. This keeps the first notice, counts exact repeats on
stderr and returns the runner's exit status. Use `pnpm exec vitest run` for
the original output.

Before starting workers, pytest checks the temporary volume against the
storage reserve for integration and contract files, storage cases and
end-to-end runs. Individual integration and contract node IDs outside
storage can still run on a small volume, as can `--collect-only`. The
diagnostic names the relevant setting. For the default temporary volume,
set `TMPDIR` to a writable directory with enough room. For `--basetemp`,
use a fresh path because pytest clears that directory.

## Checking committed migrations

From `backend/`, run
`uv run --locked python scripts/check_migrations.py --base "$(git merge-base origin/main HEAD)"`
after committing. CI compares the proposed merge with its first parent.
Preserve existing paths and contents under `backend/alembic/versions/`.
Add an autogenerated revision for an approved schema change.

## Print job responses

The queue and direct send use the same `PrintJobRead` schema. The printer
ID is present even when it is null. A job without a stock hold can omit
`stock_held`. Preserve historical evidence strings on the wire. The
presentation checks for known archived artifacts before offering a download.

After reviewing an intentional contract change, run the following command
from `backend/` to refresh both the OpenAPI snapshot and the required
TypeScript fields. Review both diffs and run `pnpm typecheck` in `frontend/`.

```bash
UPDATE_OPENAPI_CONTRACT=1 uv run --locked pytest tests/repo/test_openapi_contract.py -q
```

## Critical workflows

[The manifest](critical-capabilities.json) names the required tests.
Each selected backend CI partition checks its own `suites` entries against
passing pytest results. A parameterized node needs a passing case in each
named partition. When a partition lists `required_variants`, every named
parameter value needs its own pass there. Use stable values such as the
provider name. A display ID or an extra case cannot replace a missing
variant. A skipped case fails the check. For remote storage, the PR checks
the provider values declared directly in `pytest.mark.parametrize`. Deep CI
and release checks require passing results from the actual services. The PR
browser smoke job checks the `prSmoke` entries by configuration, file
and title. It requires a passing result for recovery, Model lifecycle,
Document creation after a lost reply, delivery of the chosen Revision
to an emulated printer and verified camera playback.
Deep CI combines passing identities from the main browser shards. Extra
tests are welcome.

Use `./scripts/test.sh critical <path>` from `backend/` to investigate one
flow. Run `./scripts/test-critical.sh` from the repository root for the full
check on Linux with Docker and Chromium. The camera fixture requires
access to its container’s private address. A filtered run of
that command fails if it omits a required test.

## Performance experiments

The default development, build, and test commands remain the authoritative
paths. These opt-in lanes make timing experiments reproducible without making
experimental tools release requirements:

```bash
cd frontend
pnpm dev:bundle                 # Vite's experimental bundled development server
pnpm build:react-compiler       # native Oxc React Compiler production build
pnpm test:fast                  # audited pure tests: threads + shared module graph
pnpm test:changed               # root tests related to the Git diff, exit 2 if none run
pnpm test:happy-dom             # compatibility/timing trial; jsdom stays authoritative
pnpm test:jsdom                 # explicit authoritative root-suite comparison
pnpm test:e2e:bundle            # full mock-API E2E against bundled development
pnpm test:perf                  # 3 baseline production-build browser samples
pnpm test:perf:react-compiler   # same browser samples with native React Compiler
```

Compare the `PRINTSTASH_PERF` JSON emitted by the two browser timing commands.
Do not enable React Compiler by default based on build time alone: first triage
its unsupported diagnostics and require a repeatable interaction-time win.

The backend suite is split into lanes, and a lane is a directory: the tier a test
lives in *is* its tier. All parallel lanes use isolated worker databases/storage
and xdist work stealing:

```bash
cd backend
./scripts/test.sh --help          # the lane table, with what each one covers
./scripts/test.sh fast -q         # usual loop: tests/unit + tests/integration, minus `slow`
./scripts/test.sh affected -q     # dependency-based selection; first run seeds its cache
./scripts/test.sh contract -q     # our clients against fakes over a real loopback socket
./scripts/test.sh e2e -q          # the whole app over ASGITransport against the fakes
./scripts/test.sh full -q         # complete pre-merge gate
./scripts/test.sh serial -q       # diagnostic reference only
```

The `postgres` and `s3` subsets run against a real PostgreSQL and a real
SeaweedFS, started as containers for the run — so `full` needs Docker running,
and stops with a message naming the prerequisite if it is not. There is nothing
to configure. It is an error rather than a skip because a green run with those
tests absent verified neither the dialect-sensitive SQL nor the upgrade path.

Outside CI, a run of one test file leaves a process behind that has imported the
application, so the next one starts at once. It loads the code again after a change
and leaves after ten minutes without a run. `PRINTSTASH_TEST_WARM=0` turns it off, and
`python scripts/warm_pytest.py stop` ends it. Longer runs take turns through
`scripts/heavy.py`, so several checkouts do not overload one host.

`affected` stores only local dependency metadata in the ignored `.testmondata`
file. `python3 scripts/test_map.py` downloads the one recorded from `main` each day for
the unit and integration tiers, so `./scripts/test.sh affected tests/unit
tests/integration` selects from its first run. It needs the packages of
`uv sync --locked --extra dev --extra full`. Treat it as a tight edit/test loop, not a substitute for `full`. Generic
S3 tests use SeaweedFS. The legacy MinIO-to-SeaweedFS migration helper can be
rehearsed manually with `./scripts/test_minio_migration.sh` when needed.

The manual **Tooling experiments** GitHub workflow runs the same lanes on a
hosted runner without adding experimental work to normal pull-request CI.

### Build or add a container image

[docker-bake.hcl](docker-bake.hcl) declares every image. Build one target or
all of them from the repository root:

```bash
docker buildx bake                   # the single container, as printstash:local
docker buildx bake api frontend      # one image per service
docker buildx bake publish           # everything a release holds
docker buildx bake --list=targets
```

A first build downloads the compiled parts from `CACHE`, which `main` refreshes
when one of them changes. Later builds reuse your machine's own layers. Set
`CACHE=` to build without the download.

To add an image:

1. Add a `target` that inherits `_image` and names itself with `tags(...)`.
2. Add it to the `publish` group if a release should hold it. The release
   workflow reads that group.
3. Add its check to `SMOKES` in
   [container_images.py](scripts/container_images.py). A release stops at a
   published image that has none. All checks run at once, so give yours its own
   container names, volumes and ports.

See [why images are declared once](docs/adr/0011-container-images.md).

### Add or update a GitHub Action

Pin each external action and reusable workflow to the full commit SHA of a
release, with the exact version in a comment on the same line:

```yaml
- uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6.1.0
```

Resolve the SHA from the action's own repository. This prints the commit for
lightweight and annotated tags:

```bash
gh api repos/actions/checkout/commits/v6.1.0 --jq .sha
```

Pin a `docker://` image to its `sha256` digest. Dependabot does not update
those images. References to this repository (`./` or `$/`) need no SHA.
`backend/tests/repo/test_ci_workflows.py` rejects any other reference.
Dependabot proposes new action versions weekly and updates the SHA and its
comment together.

GitHub raises no Dependabot alert for an action pinned to a SHA. When an
action publishes a security advisory, update its SHA and version comment by
hand instead of waiting for the weekly proposal.

Set `persist-credentials: false` on `actions/checkout` unless a later step
runs an authenticated Git command.

### Dependency updates

Dependabot proposes weekly changes for the backend uv workspace and
GitHub Actions. Frontend maintainers update the pnpm workspace manually.
For changes to the extension or native libraries, the maintainer reviewing
the dependency change checks the corresponding lockfile and job below.

| Lockfile | Required verification for the change |
| --- | --- |
| `backend/uv.lock` | Backend suites, printer core and native kernels |
| `frontend/pnpm-lock.yaml` | Frontend build, tests and browser smoke |
| `browser-extension/pnpm-lock.yaml` | Browser extension |
| `backend/rust/Cargo.lock` and `backend/packages/printstash-3mf/Cargo.lock` | Native kernels |

### Diagnose a browser smoke failure

The PR gate requires both the mesh and real-backend browser checks to pass
on the first attempt. Playwright still retries failures to capture a trace.
Its summary distinguishes a test that passed on retry (`flaky`) from one
that exhausted its attempts (`failed`). Both fail the job.

Download the artifact of the failed job from the Actions run:
`playwright-report-pr-smoke` for the real-backend journeys,
`playwright-report-viewer` for the mesh checks, or `playwright-report-harness`.
Open the relevant HTML report under `playwright-report/`. The matching subdirectory in `test-results/`
contains the first retry's trace when available. Use a disposable backend
and test credentials for reproductions. Traces can include request data.

### Check a small Library correction

Run `python3 scripts/review_candidate.py PR_NUMBER MAIN_SHA HEAD_SHA` from
a trusted checkout with a read-only GitHub CLI session. Pass the full
commit IDs you reviewed. This optional check reads GitHub metadata and the
patch without checking out PR code. It recognizes only a one-line English
Library label correction or consumption of the New collection URL flag.
It checks independent approval on the head, review threads, merge state,
the CI workflow and its PR gate, then rereads the PR for changes. The
complete set of checks must come from one workflow run. Every selected job
must pass and only the jobs excluded by the Library selection may be skipped.

Any other scope, stale result or incomplete evidence requires manual review.
A candidate still needs independent regression and security checks. The
command cannot publish, merge or prevent a later change to the base.

### Repeat a real browser spec

```bash
cd frontend
pnpm test:e2e:warm tests/e2e-real/favorites.spec.ts
pnpm test:e2e:warm --stop
```

The first run starts the API, Vite and the emulated printer and leaves them running,
and later runs skip that wait. A change to the backend replaces them. Runs share one
database, so start again with `--stop` if a failure could come from an earlier run.
The servers leave after fifteen minutes without a run.

### Compare CI timings

From the repository root, use Python 3.11+ and an authenticated GitHub CLI
with read access to Actions and repository contents. This reads CI metadata
without downloading logs or triggering workflows.

```bash
python3 scripts/ci_timings.py 2026-12-20T19:30Z 2026-12-20T19:48Z 2026-12-20T20:04Z --jobs
```

The three timestamps define two adjacent windows by run creation time.
Each includes its start and excludes its end. Compare PRs and pushes to
`main` separately within the same `ci.yml` blob at the run head. That blob
is a proxy when a PR's merge commit differs from its head. Attempt 1 gives
the first-pass rate. Later attempts retain elapsed time since creation,
including the delay before retry, and exclude inherited jobs with matching
names and execution timestamps.

Read each timing as median / nearest-rank p90 (sample count), in seconds
except for summed runner minutes. Missing measurements show as `n/a`.
`gate` ends at PR gate completion and `green` selects successful attempts.
`last` counts the last worker to finish, including ties. With `--jobs`,
`wait` runs from job creation to start, `prep` ends at the first recognized
test step and `tests` sums those steps, including any combined build work.
Parallel jobs accumulate runner minutes simultaneously. `main_overlap`
counts wall seconds until the gate with at least one observed main job
running. It can miss runs created outside the selection and cannot establish
runner contention.

For offline use, add `--fixture path.json`. Supply an array of runs with
`event`, `head_branch` for pushes, `created_at`, `workflow_sha` and ordered
`attempts`. Each attempt contains its `conclusion` and the GitHub `jobs`
array, as in the [offline CLI test](backend/tests/e2e/scripts/test_ci_timings.py).
An empty window prints `No data`. Two empty windows exit 3. A read failure
exits 1 and invalid arguments exit 2. Narrow the range if GitHub truncates
the result.

## Project Boundaries

- Self-hosted first. Cloud-style features should stay optional.
- API-first. The web UI should use the same API available to scripts.
- SQLite/local disk should remain the easiest path.
- Heavy mesh dependencies must stay lazy-loaded.
- The OrcaSlicer hook must never block an export because the server is down.

See [README.md](./README.md) for the deeper architecture notes.
