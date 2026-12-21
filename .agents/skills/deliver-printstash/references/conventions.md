# Git, PR, and changelog conventions

These are the binding repository conventions. Current instructions take
precedence over historical branch names in git history.

## Branches

Create one short-lived branch per requested task or audit from an
up-to-date `main`. The branch name describes the work:

```
feat/73-material-aware-dispatch
fix/69-bambu-report-subscription
docs/provider-validation
chore/dependency-refresh
```

Use the conventional type that matches the change (`feat`, `fix`, `perf`,
`refactor`, `docs`, `test`, `chore`, or `ci`), followed by an issue number when
one exists and a short kebab-case slug. Never prefix a branch with `codex/`.
Merge every branch through its own PR;
do not aggregate unrelated work on a version-number branch.

**One session, one branch.** Pick the branch at the start of a session and put
every change there. Do not create a second branch, a fallback name, or a new
branch that carries earlier changes forward unless the user explicitly asks
or a named plan explicitly calls for a separate branch. A restarted or
replacement agent (including a delegate) continues on the same branch, after
checking what the previous agent already committed or pushed. If the intended
branch name is already taken, stop and ask instead of choosing another.

A release is assembled from completed PRs already merged to `main`. If branch
protection requires a PR for the final version/changelog edits, use a
short-lived `chore/release-X.Y.Z` branch containing release metadata only—no
feature or fix implementation. Semver while 0.x: patch (0.x.Y) = fixes only;
features bump the minor.

## Commits

Conventional commits with a scope; imperative, lower-case subject. Real
examples from history:

```
fix(printers): dedupe print-job history import case-insensitively
feat(auth): rate-limit login and refresh (P3-02)
perf(rbac): resolve accessible collections in one query
test(storage): SeaweedFS integration fixture; fix S3 bucket auto-create
refactor(ui): migrate connect/config cards to shadcn semantic tokens
docs(roadmap): drop "a public cloud service" from Not Planned
chore(release): bump to 0.8.5
ci: pin QEMU binfmt image to fix arm64 build hangs
```

Backlog IDs from `reports/05-master-triage-backlog.md` (e.g. `(P3-02)`) go in
parentheses at the end when the commit closes one.

Commit as the repo's configured identity (`git config user.email`) — never an
address from session context; GitHub attributes by verified email.

## Pull requests

- Group all changes for one requested task or audit in a single PR unless the user explicitly asks to split them; organize the description so the whole result is reviewable
  (`CONTRIBUTING.md`).
- Fill `.github/PULL_REQUEST_TEMPLATE.md`: Summary bullets, the three Testing
  checkboxes (check them truthfully), and Notes for any schema, API, storage,
  or printer-provider behavior change.
- Fill **Visual changes** with [images or a GIF](visual-evidence.md) when the
  PR changes something people can see. Otherwise write "None" and why.
- Title reads like a commit subject: `fix(backup): quiesce background loops
  during restore`.
- Link the issue on the body's first line so the PR and issue lifecycles stay
  tied:
  - Fully addresses it → `Closes #X`; GitHub closes the issue when the PR
    merges into `main`. Each issue needs its own keyword:
    `Closes #12, closes #34` (`Closes #12, #34` closes only #12).
  - Partially addresses it → `Refs #X`, plus a line naming what remains open.
    The PR still shows on the issue timeline; the issue stays open.
  - "Fully" means every acceptance point in the issue, not just the headline
    symptom. When unsure, use `Refs`: a missed close costs one click, a wrong
    close silently buries unfinished work.
  - Only `close`/`fix`/`resolve` (and their -s/-d forms) auto-close;
    "addresses" or "related to" do not.
- Behavior changes, larger features, and data-model/API changes should have an
  issue first (`.github/ISSUE_TEMPLATE/` has bug_report and feature_request
  forms).

## Changelog

`CHANGELOG.md`, newest release first. Entry format used by recent releases
(0.8.x+):

```markdown
## X.Y.Z

### Security
### Fixed
### Performance
### Added
```

Only include sections that apply. Bullets are user-facing sentences (bold
lead-in for headline items), not commit subjects. User-facing feature/fix PRs
update the appropriate section under `## Unreleased`. The final release commit
promotes that content to `## X.Y.Z` and restores an empty `## Unreleased`.
Upgrade-behavior warnings go in a bold callout line at the top of the release
entry (also surfaced in the GitHub release body — see
[release.md](../../create-printstash-release/references/release.md)).

## Versioning

The version lives in a triple that must always match:

- `backend/pyproject.toml` → `version`
- `backend/app/core/config.py` → `app_version`
- `frontend/package.json` → `version`

Plus the git tag `vX.Y.Z`. Bump all three in one `chore(release): bump to
X.Y.Z` commit; never bump outside a release.

**Fourth thing, easy to forget:** `frontend/src/lib/changelog.ts` — its
`CHANGELOG[0]` entry is the in-app "Settings → About" changelog, and
`changelog.test.ts` asserts `CHANGELOG[0].version === package.json`'s version.
Bumping the triple without adding a matching `CHANGELOG[0]` entry here passes
everything locally except this one frontend test, and fails CI on that alone.
Add the entry (prose bullets, no markdown, same content as the `CHANGELOG.md`
entry condensed) in the same commit as the version bump.

## Handling breaking changes

Avoid them while self-hosters auto-upgrade. If unavoidable:

- Migration path required (Alembic migration + data backfill — see
  [backend.md](../../backend-engineering/references/backend.md)).
- Document in the changelog's bold callout line and `UPGRADE.md`.
- Never silently change API response shapes; additive changes only within a
  0.x line where possible, and note anything else in the PR's Notes section.
