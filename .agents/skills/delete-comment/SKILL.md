---
name: delete-comment
description: Review and remove code comments in a PrintStash path, preserve decisions in ADRs and check the comment ratchet.
---

# Delete comments

1. Start with [PrintStash](../printstash/SKILL.md). Use the requested files or directory. With no path, inventory tracked source and choose a coherent owner for the first pass. Record the base commit and outstanding paths under ignored `reports/`. Inspect the current diff first.
2. Run the comment inventory described in [Contributing](../../../CONTRIBUTING.md#code-comments). Inspect every candidate in the selected files in context. Trace calls and tests, then use history when a claim depends on a past migration. Treat automated labels as leads.
3. Preserve legal notices, executable directives, shebangs, tool-required safety justifications, test contract headers and API documentation used by consumers. Leave generated outputs, vendored code and merged migrations to their owners. Keep docstrings and text in literals intact.
4. Give each remaining comment one disposition in a private ledger.

| Category | Evidence and action |
| --- | --- |
| Tautology | Names, types or assertions already say it. Delete the comment. |
| Stale | A caller, test or replacement contradicts the claim. Delete it and identify the current owner. |
| Excuse | The code still takes a shortcut. Verify the consequence, [find or file a follow-up](../to-printstash-ticket/SKILL.md) with a reproducer and acceptance test, then delete the excuse. If publication needs authorization, keep a draft and flag the pending issue. |
| Decision Record | A non-obvious choice protects an invariant. Move its reasoning to the relevant [ADR](../../../docs/adr/0003-print-dispatch.md), linking the implementation and proof. Group related decisions. Use the next available number for a new record and allowlist its exact path. |

5. Keep the patch behaviour-preserving. Check line breaks, token boundaries, JSX whitespace, directives, doctests and strings. Compare parsed code before and after where possible. If the rationale is unclear, record the unresolved case for review and leave it in place.
6. Run the lint check against the original base, the affected tests, formatting and documentation checks. Verify the check rejects a new comment and accepts its removal. Report full lines removed, inline edits, protected cases, remaining work, ADRs and issues separately. Follow [delivery](../deliver-printstash/SKILL.md) for the reviewed batch.
