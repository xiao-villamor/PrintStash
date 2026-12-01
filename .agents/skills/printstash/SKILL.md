---
name: printstash
description: Work on PrintStash implementation, testing, releases, providers, capture, UI, or roadmap decisions. Invoke at the start of every PrintStash task, then follow the routing table to load only the references the task needs.
---

# PrintStash

Self-hosted 3D print library (Models, G-code Revisions, printers, filament).
Local-first: SQLite + local FS default; Postgres/S3 optional; no hard deps on
Redis/queues/cloud. `AGENTS.md` (layout, commands, hard rules) is binding.

## Establish scope

Read [AGENTS.md](../../../AGENTS.md) for repository rules. Check the branch and
working tree before editing. Continue existing task work on its branch. Start
independent work from current `main` and preserve unrelated edits. Work in
the active session unless the user explicitly requests subagents.

Read [CONTEXT.md](../../../CONTEXT.md) before library, trash or storage changes
and [DESIGN.md](../../../DESIGN.md) before UI work. For local setup use
[CONTRIBUTING.md](../../../CONTRIBUTING.md).

Check the published version with `gh release view --json tagName` or
[GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases/latest).
For merged work awaiting release, check `Unreleased` in the
[changelog](../../../CHANGELOG.md) on `main`. Verify support claims against
[provider support](../../../docs/provider-support.md) and
[known limitations](../../../docs/known-limitations.md). Use the
[public roadmap](../../../docs/roadmap.md) for planned work. Private plans and
validation records stay in `reports/`. When a private plan is absent, use the
public roadmap and changelog.

## Task routing

| Task | Read |
| --- | --- |
| Branch, commit, PR, changelog | [references/conventions.md](references/conventions.md) |
| Cut / publish a release, version bump | [references/release.md](references/release.md) |
| Any code change (types, errors, fallbacks) | [references/code-principles.md](references/code-principles.md) — invalid states unrepresentable, no free strings, no magic fallbacks |
| Backend, config | [references/backend.md](references/backend.md) |
| Background work: Job definitions, sources, lanes, derivative kinds, recipe bumps | [references/background-work.md](references/background-work.md) |
| Feature access patterns, new filters, database-backed jobs or scale regressions | [Database performance and scale tests](references/database-performance.md) |
| Schema change, migration, soft-delete query | [references/database.md](references/database.md) — autogenerate only; SQLite constraint work needs `op.batch_alter_table` |
| Write, change, or audit tests (any layer) | [references/testing.md](references/testing.md) — coverage matrix mandatory; then its per-runtime reference |
| Run the suites, chase a failure, move a coverage floor | [references/running-tests.md](references/running-tests.md) |
| Frontend / UI change | [Frontend workflow](references/frontend.md), including prototype fidelity before editing and [UI capture](../ui-capture/SKILL.md) for browser verification |
| UI design, visual feedback, or accessibility review | [PrintStash design](../printstash-design/SKILL.md) |
| Pending Imports, URL capture, provenance, provider connections, or browser extension | [references/capture.md](references/capture.md) plus backend/frontend reference(s) for the layers changed |
| Printer providers (new or changed) | [references/providers.md](references/providers.md) |
| Artifact uploads, delivery, previews, external libraries, or compute | Start with the corresponding [operator guide](../../../docs/README.md) for the behavior and [backend architecture](references/backend.md) for its owner |
| Storage transports: new remote storage service, OpenDAL bump, provider catalogue | [references/storage-transports.md](references/storage-transports.md) |
| Implement work from a named private plan | The named file in `reports/`; read only its shared constraints and the relevant work card |
| "What's next" / roadmap planning | `reports/14-implementation-plan-to-1.0.0.md` when present (needed section only), otherwise `docs/roadmap.md` + `CHANGELOG.md` |

## Verify and deliver

- Every production change ships with tests. Start with the test-design reference
  and include its behavior matrix in the PR and response. For data-integrity or
  security fixes, write the failing test first. Cover a new feature's headline
  capability with an e2e test.
- Run the affected checks from the test-running reference. For UI changes,
  verify the actual preview, interactive states and persisted writes. Use a
  1920×1080 desktop viewport with the navigation sidebar collapsed by default.
- Update affected guides and add a changelog entry for user-facing changes.
  Keep separate website work in scope only when requested.
- Commit task-owned changes with the repository's configured identity, push the
  branch and open or update its PR. Verify required CI, including `PR gate`,
  on the latest commit. Report the PR URL, commit and result, or identify the
  specific blocker. Start Deep CI only on explicit request. For a release, use
  the ordered release checklist and its exact-commit publication gates.
