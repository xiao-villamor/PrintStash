# Frontend

Vite + React + TypeScript. App features live in `frontend/src/features/`,
routes in `frontend/src/routes/`, and shared packages in `frontend/packages/`.
**`DESIGN.md` is binding** — read it before adding or restyling anything; this
file only routes and adds the checklist.

## State and integration ownership

Before changing queries, mutations, navigation, sessions, events or protected assets,
inspect the owning feature under `frontend/src` and use its public interface.
The dependency gate enforces package, transport and feature directions. Preserve
stable Library snapshots, conditional editing and Job recovery.

A new read declares its response-shaping key and cancellation. A write declares
its captured authority, confirmed receipt and affected reads at the feature owner.
A form retains its original base while dirty; conflict or unknown outcome requires
explicit review. Validate these behaviors through the real Query/router/transport
harness and the relevant browser flow before reporting the change complete.

## UI change checklist

- [ ] Compose existing primitives from `src/components/ui/` (button, card,
      modal, drawer, dropdown-menu, tabs, confirm-modal, empty-state, …).
      Never hand-roll an overlay.
- [ ] Semantic tokens only: `bg-primary` + `text-primary-foreground` pairs,
      `ring-ring`, named radius/type/z scales. No `[var(--…)]`, no
      `text-white` on primary, no `rounded-[6px]`, no `z-[60]`.
- [ ] Motion: use the named curves in `DESIGN.md` (`ease-out`, `ease-in-out`, `ease-settle`) + `duration-press|fast|slow`.
      The zero-counts are load-bearing: no `transition-all`, no `ease-in`, no
      raw durations/cubic-beziers, nothing over 300ms, route navigation never
      animates. `duration-200` is a finding — it's `duration-fast`.
- [ ] New value needed? Add it as a token in `globals.css` +
      `tailwind.config.cjs`, never as a one-off.
- [ ] Check light and dark themes with the semantic tokens in `DESIGN.md`;
      keep action and foreground tokens paired.
- [ ] Provider/feature gating: disable unsupported actions from the API's
      capability flags; label beta providers as beta. Don't present roadmap
      features as available.

## Prototype fidelity

Use the [PrintStash design skill](../../printstash-design/SKILL.md) for design
work and visual feedback.

For a redesign, write down the operator's next decision before moving controls.
Use the Mobbin MCP only when the user explicitly asks to use Mobbin for the
current task. Translate relevant reference patterns into the PrintStash
components and tokens in `DESIGN.md`.

Use the Impeccable layout and clarify passes when requested, then check the
render for hierarchy, spacing, keyboard focus, long labels, and read and write
states. A detector can catch mechanical issues. The actual browser walkthrough
checks whether a person can finish the task. Use the [UI capture workflow](../../ui-capture/SKILL.md) for the walkthrough.

In catalog and settings flows, place the selected record's name and actions
together. Keep the value that drives the next decision prominent and put
infrequent technical detail behind a disclosure. When a selectable record
lacks setup data, name the missing input alongside the choice and link to the
place that can resolve it.
Let a short catalog list end with its last record. Use the inspector's space
for data that explains the main value or connects the record to its real usage.

When implementing a supplied prototype or correcting a visual mismatch:

1. Read the current source HTML, CSS, event handlers and assets for the exact
   page and state. Record the source-to-component mapping and required states
   in the private work record. Include reading, empty, editing, focus, pending,
   error and narrow layouts where the control supports them.
2. Compare the rendered prototype and application at the same viewport, theme
   and zoom. Inspect computed dimensions and box sizing where source CSS values
   render differently. Match the reference's interaction contract as well as
   its appearance: keyboard submission, blur, cancellation and validation.
3. Identify data differences separately from layout differences. Use real
   response fields for product data. Report absent API capabilities or undefined
   prototype states explicitly; sample values are demonstration data, not product
   defaults. An adaptation must be identified as an adaptation.
4. Exercise the exact preview URL given to the user with its normal data source.
   Confirm successful requests, visible receipts and persistence after reload.
   For editable controls cover empty input, duplicates, repeated edits, focus
   movement and failed saves as applicable. Resolve unexpected network or console
   failures before handing off the affected flow.
5. Isolated fixtures and request overrides may support regression tests or
   same-content visual comparisons. Label that evidence and also validate the
   ordinary preview without per-capture response overrides. Keep a demonstration
   server's read/write behavior consistent with the endpoints the UI calls.
6. Finish the visual correction before running the affected functional checks
   when the user requests that order. Passing tests establishes only the
   behaviors asserted; it does not establish visual parity.
7. Report only pages and states actually compared. Each claimed corrected state
   needs a reference comparison and each claimed working action needs a successful
   interaction on the shared preview. List remaining mismatches specifically.

## Validate

```bash
cd frontend
pnpm lint          # oxlint (+ vendored anti-slop plugin) — report the exact count from the run
pnpm format:check  # oxfmt — formatting is a CI gate; `pnpm format` writes
pnpm typecheck     # tsc --noEmit, root + both workspace packages
pnpm exec vitest run <affected-test-paths>  # logic in the changed component or flow
```

Choose affected files and browser specs with [running tests](../../run-tests/references/running-tests.md).

Writing or changing tests (vitest or Playwright): [test design](../../create-tests/references/testing.md)
and its [frontend](../../create-tests/references/tests/frontend.md) / [Playwright](../../create-tests/references/tests/playwright.md) references.

The frontend lints with **oxlint**, formats with **oxfmt**, and typechecks with the
**TypeScript 7 native compiler**. There is no ESLint and no prettier — do not
reintroduce them, and do not hand-format: run `pnpm format`.

`tools/oxlint/anti-slop/` is a vendored copy of the
[anti-slop](https://github.com/dmmulroy/anti-slop) plugin. Its rules reject
low-evidence typing: `unknown` in a contract, `as` chains, `Record<string,
unknown>` dictionaries, `typeof` narrowing instead of boundary parsing, and
`vi.mock` module mocks. When one fires, **fix the typing** — never add a cast, a
blanket `SAFETY:` comment, or a rule suppression to get past it. A `SAFETY:`
comment must state the specific checked invariant for that one site.

To see edits live: `:3000` is the prebuilt Docker image (no HMR) — run
`pnpm dev` on a spare port instead.

## Design history

The motion/token system was built through `docs/plans/001–007` (motion
foundation → state-transition polish). Consult those only when questioning why
a rule exists; `DESIGN.md` is the current binding summary.
