<!-- First line: `Closes #X` if this PR fully resolves the issue (it closes on
merge; one keyword per issue), or `Refs #X` if it only partially addresses it,
with a note on what remains.

Read the pull request policy in CONTRIBUTING.md first. A maintainer closes a
pull request that does not link an accepted issue, without review. -->

## Contribution policy (external contributors)

- [ ] The linked issue was accepted by a maintainer before I opened this PR
- [ ] This is my only open PR, or a maintainer asked for more
- [ ] I have read every line of this change and can answer review questions
- [ ] AI tools used, if any, are named here:

## Summary

- 

## Visual changes

<!-- For a change people can see: a before/after PNG pair for a layout or
state, a GIF of up to 15 seconds for an interaction or motion. Drag files
here, or follow .agents/skills/deliver-printstash/references/visual-evidence.md.
Use synthetic data only: published images are public and permanent.
Otherwise write "None" and why. -->

## Testing

- [ ] `cd backend && ./scripts/test.sh full` green, or not needed
- [ ] `cd frontend && pnpm lint && pnpm format:check && pnpm typecheck && pnpm test` green, or not needed
- [ ] Manual test notes included, or not needed

## Coverage matrix

<!-- Required whenever tests were added or changed — a one-line assertion edit
counts. One row per observable behaviour, which is also one test function.
Derive expected outcomes from requirements (the issue, CONTEXT.md,
docs/provider-support.md, the router contract). Walk the implementation for
additional paths. Use current observable behavior as the baseline when an
explicit behavior-preserving refactor needs characterization.

Every row ends at ✅ `<tier dir>/<file>::<test>`, ❌ missing, or ⏭️ N/A — reason.
Zero unexplained ❌ is the definition of done.

Format: .agents/skills/create-tests/references/testing.md -->

| # | Behaviour | Category | Precondition / input | Observable outcome | Tier | Status |
|---|-----------|----------|----------------------|--------------------|------|--------|
|   |           |          |                      |                    |      |        |

### Tier check

<!-- The directory is the tier. Tick the ones this PR added to. -->

- [ ] `unit/` — pure logic, or a fault that cannot be reproduced for real
- [ ] `integration/` — **the default**: any router, any DB write, any RBAC or live/trashed rule
- [ ] `contract/` — our client against a real fake over a loopback socket, with **no mocking inside**
- [ ] `e2e/` — one test for the feature's headline capability
- [ ] `frontend/src/**/__tests__/` or `frontend/tests/e2e-real/`

### Self-check

- [ ] Every new test file opens with a contract header saying what it defends
- [ ] Every new test asserts **one** behaviour — no name contains "and"
- [ ] Python tests use neither `skip` nor `xfail`. Any frontend `.skip` links to an issue. No commented-out tests.
- [ ] Every new endpoint has a 401 row and, if it is role-gated, a 403 row

### Fixtures and factories

<!-- `tests/factories/` is the only place that knows how library state is
encoded. A hand-built row that encodes it wrongly inserts cleanly and is then
invisible to the code under test — the test passes against nothing.
Rules: .agents/skills/create-tests/references/tests/fixtures.md -->

- [ ] Rows come from the `make_*` fixtures — nothing assembled inline, no new
      module-local `_make_*` helper, no hard-coded value in a unique column
- [ ] Intent keywords used instead of their columns (`trashed=`, `provider=`,
      `recommended=`, `scanning=`, `uploaded=`)
- [ ] **Entity changed?** Its builder, protocol and `make_*` fixture updated in
      this PR, and any new promise has a row in `tests/repo/test_factories.py`
- [ ] Any new scenario has three callers and says why its shape is a unit

## Notes

Mention any schema, API, storage, or printer-provider behaviour changes.
