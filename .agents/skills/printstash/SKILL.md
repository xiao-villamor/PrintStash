---
name: printstash
description: >
  Start here for any PrintStash task. Routes project workflows and identifies the sources for roadmap and release status.
---

# PrintStash

Use [AGENTS.md](../../../AGENTS.md) for binding repository rules and task routing.
Load the matching workflow and engineering rows. Read any narrower `AGENTS.md`
before working in that scope. A cross-layer change loads integration and
both engineering owners. A test change loads the test-design policy before
choosing an execution lane.

- **Locate a behavior** in [APP-MAP §3](../../../APP-MAP.md#3-feature-map).
  Check [first tests by workflow](../../../APP-MAP.md#first-tests-by-workflow)
  for a matching assertion. From the repo root, use `git grep -n -F 'symbol' -- path`
  and read the matching ranges (`sed -n '40,65p' file`). Trace the owner and
  caller to the assertion that would fail if the behavior broke. If a link
  has moved, search by symbol across the checkout. Then
  [choose the verification scope](../run-tests/references/running-tests.md#choose-the-smallest-useful-test-scope).
- **Current behavior:** code and maintained [guides](../../../docs/README.md).
  Verify claims against [provider support](../../../docs/provider-support.md)
  and [known limitations](../../../docs/known-limitations.md).
- **What shipped:** GitHub Releases for published versions, and
  [CHANGELOG.md](../../../CHANGELOG.md) for release notes and Unreleased changes.
- **What is next:** [pick up an issue](../pickup-printstash/SKILL.md) or consult
  the [roadmap](../../../docs/roadmap.md). For named private plans, use the
  shared constraints and relevant work card in the specified `reports/` file.
  If a private plan is absent, use public sources and identify any missing input.
- **Release:** [create-printstash-release](../create-printstash-release/SKILL.md).

## Verify a proposed product gap

For roadmap research or competitor comparisons, start with the [delivered capability
inventory](references/product-capabilities.md). Describe the operator's task
and the exact step the proposal would add. Check the latest published tag and
upstream main separately when their commits differ. Issue counts, open PRs and
omissions from an overview are leads. Trace each shortlisted task from its
user-facing entry point to the owning operation and a test of the outcome.

- For assistant control, follow the registered [workspace
  tools](../../../backend/app/bootstrap/mcp.py) and [printer
  tools](../../../backend/app/bootstrap/mcp_printers.py) to their routes. Check
  tool composition, grants and provider limits against the [MCP protocol
  tests](../../../backend/tests/e2e/test_remote_mcp.py).
- For manufacturing, distinguish defining a [multipart
  model](../../../docs/multipart-builds.md) from running a [physical
  build](../../../backend/app/api/v1/multipart_builds.py). For Statistics,
  inspect the tool's returned fields and the [analytics
  routes](../../../backend/app/api/v1/analytics.py) for the requested decision.
- For a performance proposal, identify the operator's workload, cold or cached
  state, time to first useful result and time to completion. Record a bounded
  observation as partial when the run stops early.

Report what the operator can already accomplish, through which interface, and
the smallest remaining step. Cite the checked revision and evidence. Mark an
unverified capability as unknown. Keep measurements and exploratory rankings
in the private work record.
