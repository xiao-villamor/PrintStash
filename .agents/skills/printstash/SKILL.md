---
name: printstash
description: >
  Start here for any PrintStash task. Locate or explain a workflow, find its owner, or check roadmap and release status.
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
- **Explain how it works.** Follow one concrete action from its entry point
  through the responsible code to the result the user sees. Identify where
  state lives, a failure path that changes the outcome, and the test that
  distinguishes the two. Link the relevant symbols. For a live demonstration,
  use [verify-workflow](../verify-workflow/SKILL.md).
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
- **Roadmap research or a competitor comparison:** follow [verify a proposed
  product gap](references/product-capabilities.md#verify-a-proposed-product-gap).
