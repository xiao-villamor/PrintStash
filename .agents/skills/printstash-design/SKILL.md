---
name: printstash-design
description: Design or review PrintStash screens, accessibility, interaction feedback and motion. Choose a UI skill for the specific problem and check the rendered result.
---

# PrintStash design review

Use [DESIGN.md](../../../DESIGN.md) for PrintStash typography, tokens, components, and motion. The [frontend reference](../frontend-engineering/references/frontend.md) covers integration and prototype fidelity. [UI capture](../ui-capture/SKILL.md) covers browser evidence.

## Choose the interaction before styling it

1. Open the actual screen with realistic data. Record the operator's task, the exact point where the current design gets in the way, and the functions the change must preserve. Capture the state the user identified, including an open menu or dialog if relevant.
2. Compare neighboring PrintStash screens and any supplied reference. [Choose a UI skill](#choose-a-ui-skill) for the problem you observed. When Impeccable is requested and installed, run its context command and the relevant layout, clarify or polish pass.
3. Use the Mobbin MCP only when the user explicitly asks to use Mobbin for the current task. Read its best-practices and targeted redesign guidance, inspect the images, and cite the applicable patterns. Adapt references to PrintStash's visual language and assets. Never copy a reference screen.
4. Use Apple HIG for familiar interaction behavior, clear labels, and the placement of secondary or destructive actions. Read the relevant guidance, such as [Buttons](https://developer.apple.com/design/human-interface-guidelines/buttons), [Menus](https://developer.apple.com/design/human-interface-guidelines/menus), or [Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts). Adapt the behavior to PrintStash's web interface.

If a tool is unavailable, record the failure and continue with the available evidence. Distinguish a design decision from a reference observation.

## Choose a UI skill

Read only the matching `.agents/skills/<name>/SKILL.md` in this checkout, even
when a personal skill has the same name. The pinned sources are Damir
Sokolovsky’s [Unslop](https://github.com/heydamir/unslop),
[Emil Kowalski’s skills](https://github.com/emilkowalski/skills) and the
[UI skills in Noodle](https://github.com/poteto/noodle/tree/main/.agents/skills).

| Question | Skill | What to check in PrintStash |
| --- | --- | --- |
| Does the screen look generic or cluttered? | `unslop` | Identify what competes with the operator’s next action. Preserve useful data and controls. |
| Which visual direction fits a new prototype? | `frontend-design` | Compare alternatives against the same operator task and sample data. |
| Why does a row or card look uneven? | `make-interfaces-feel-better` | Inspect icon alignment, wrapping, hit areas and changing figures. |
| Can the user tell what happened after an action? | `interaction-design` | Walk focus, pending, success, failure and retry states. |
| Would motion help explain a state change? | `emil-design-eng` | Check frequency and purpose before adding motion to the shared primitive. |
| Does existing motion jump or lag? | `improve-animations` | Use `review` for feedback, `interrupt` for rapid reversal or `performance` for dropped frames. |
| Can realistic data break the layout? | `break-ui` | Try long Artifact names, translated labels, missing previews and zero or large counts with disposable data. |

Use the skills for design judgment. [DESIGN.md](../../../DESIGN.md#motion)
governs components, tokens and timing, including the 300ms ceiling and
instant navigation. Follow the [preview rules](../../../AGENTS.md#prototype-driven-ui)
and [task cleanup](../../../AGENTS.md#task-completion) even when a skill
suggests other viewports or a running demo. Keep plans, demo controls and
stress fixtures in a disposable prototype under `reports/`. A review stays
read-only.

## Review what ships

- Compare before and after at the same theme, viewport, and sidebar state. Inspect context around the control as well as its open state. For a reported visual fault, check the width where it occurred.
- Read the real labels, dates, notes, and counts. Check priority and alignment, truncation, empty and populated states, the open overlay's anchor, and whether actions compete with status or data.
- Measure contrast from rendered colors in both themes. Sample normal, hover, keyboard focus, and disabled or pending states as applicable. Check the actual label, its surface, and the visible focus indicator.
- Walk the action by pointer and keyboard. Verify dismissal and focus return, and confirm a write after reload using a disposable record. Review permission and failure states through the affected tests.
- Keep captures and measured findings in a private report. Link the report when requested. State which screens and states you actually exercised.
