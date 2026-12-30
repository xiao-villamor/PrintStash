---
name: run-tests
description: >
  Run or troubleshoot PrintStash verification, select local lanes and CI shards, or assess a coverage-floor result.
---

# Run tests

Start with the smallest run that can falsify the claim, and leave the suites to
the pull request's CI. The [scope table](references/running-tests.md#choose-the-smallest-useful-test-scope)
says what to run before pushing. A changed schema, storage, transport or worker
contract also needs its caller tests and the environment that exposes the
difference, such as PostgreSQL or a provider contract.

`PR gate` is the required handoff gate, on the final commit. Start Deep CI only
when the user explicitly requests it, or for release verification.

## Run the selected lanes

For a mapped workflow, start at the repository root with
`python3 scripts/first_test.py library collection filter`. Substitute action
words or a path from the [workflow map](../../../APP-MAP.md#first-tests-by-workflow).
The command prints the owner and a first check. Use the affected callers to
choose any additional checks.

```bash
# from backend/
uv sync --locked --extra dev  # once in a clean checkout
./scripts/test.sh fast <affected test paths> -q
./scripts/test.sh fast 'tests/<path>.py::TestClass::test_name' -q  # one test
uv run ruff check app/ tests/
uv run ruff format --check app/core app/db app/schemas packages/printstash-core/src
uv run python scripts/check_ty.py <changed files>
# whole project, minutes each; CI runs both
uv run python scripts/check_pyright.py
uv run --locked --extra dev --extra full --extra gpu python scripts/check_ty.py --required

# from backend/packages/printstash-core/
./scripts/test.sh all <affected test paths> -q

# from frontend/
pnpm install --frozen-lockfile  # once in a clean checkout
pnpm exec vitest run <affected test paths>
pnpm exec vitest run <test file> -t '<test name>'  # one test
pnpm lint && pnpm format:check && pnpm typecheck
pnpm exec playwright test tests/e2e/thing.spec.ts
pnpm test:e2e:warm tests/e2e-real/thing.spec.ts  # servers stay up; end with --stop
```

- Name one backend test file per run while you iterate. It starts from a
  [loaded process](../../../CONTRIBUTING.md#focused-verification) in about a second.
- `./scripts/test.sh --help` lists the other backend lanes.
- If the scratch check reports insufficient space, follow its
  [volume guidance](../../../CONTRIBUTING.md#focused-verification).
  Always give `--basetemp` a new path because pytest clears it.
- For repeated jsdom scroll warnings in a local run, use
  `node scripts/vitest-compact.mjs <test file>` from `frontend/` with the same
  Vitest selectors. Use the regular command for the full diagnostic sequence.
- CI rejects increases in either total for `backend/app`, counting uses of
  `Any` and type-ignore comments separately. See the
  [type checks](../../../CONTRIBUTING.md#required-ty-check). Pyright alone exits 0
  on a configuration error, so run the script.
- An unresolved `opendal` import in the type check means the environment lacks an
  optional extra: `uv sync --locked --extra dev --extra full`.
- The format check covers the scope CI reads. Format only the other files you
  changed.
- After committing and before each push, run the
  [preflight](../../../CONTRIBUTING.md#before-a-push) from the root. It includes the
  [comment ratchet](../../../CONTRIBUTING.md#code-comments), which refuses a new
  prose comment in production code or tests. Required test headers, tool
  directives and safety justifications are allowed.
- The [real browser suite](../create-tests/references/tests/playwright.md#run-the-real-suite-beside-other-work)
  needs private ports, and a converter setting when Docker is absent.

Read a check's exit status, not its last line. A pipe reports the status of its
last stage, so `pytest … | tail` succeeds on a red test, and a formatter prints
"Finished" below its errors. Trim long output like this:

```bash
set -o pipefail; ./scripts/test.sh fast <paths> -q 2>&1 | tail -20
```

If a selection finds no tests, fix the path or marker. An empty run is not a pass.

## Diagnose a failure

Capture the failing test, lane, commit, and full assertion before changing
anything. Re-run the focused path with the same inputs. Compare the base commit
when deciding whether the failure predates this task. For a known symptom, a
failure that appears only in a lane, an API campaign finding, a merge, or a
coverage floor, read [running tests](references/running-tests.md). Preserve the
assertion and the environment constraints. If a test needs an edit, use
[create-tests](../create-tests/SKILL.md).

Report the exact commands and outcomes, including inherited and environment
failures. If a lane was not run, say which and why.
