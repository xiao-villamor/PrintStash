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

## Effects

An effect belongs in the `use-*.ts` hook that owns the listener, timer, observer,
request or viewer. Elsewhere the total may only go down: CI rejects a change that
adds one to a screen. `scripts/check_effects.py --list` shows what is left.

Before adding or keeping an effect, identify its trigger, the owner of the
value, what it updates and what must stop when the input changes or the view
unmounts. Choose the simplest path that preserves the behavior.

| Trigger | Pattern to replace | Preferred owner and action |
| --- | --- | --- |
| Props or state change | `useEffect(() => setTotal(items.length), [items])` | Calculate `const total = items.length` during render. |
| Submit, retry or confirm | An effect watches a command flag | Call the feature command in the event handler. Verify one submission per confirmation. |
| Server data changes | Fetch, copy and poll a server snapshot in the view | The [feature's Query options](../../frontend-backend-integration/SKILL.md) own keys, cancellation and refresh. Pass the signal to the transport. Invalidate affected reads after a confirmed write. |
| Two controls need the same value | Publish local `open` to the shell with `setSavedViewsOpen` after render | Let the [nearest shared owner](views-navigation.md) hold one value. The trigger reads it and the menu reports changes through its event. Test dismissal and focus restoration. |
| The parent needs a value the child computes | `useEffect(() => onReadyChange(ready), [ready])` | Compute it in a `use-*.ts` hook that both call, as `useOverviewUnavailable` does. Hand out an imperative object with `useImperativeHandle`. |
| A store outside React changes | Subscribe in an effect and copy it with `setTasks(listTasks())` | `useSyncExternalStore`, wrapped once as in `useTasks`. The read returns the same reference until the store changes. |
| The account changes | `onAuthChange` in an effect of the screen | `useSessionChange(forget)` clears what the view holds for the account that left. |
| A command outlives its view, account or permission | `live` and `active` refs with their own effect | `useCommandLifecycle()` holds the one pending command and tells whether its answer still belongs to the view. |
| Code after an `await` needs the newest prop | A ref written by an effect | `useLatest(value)`. Inside an effect, prefer `useEffectEvent`. |
| A route changes | Copy search params into state or repair the URL from several children | Read filters from the route. Navigate in the initiating action. The route owner consumes a one-shot intent once it can accept or reject it, preserving unrelated filters. |

### Opening a draft

A preselection belongs to the [opening session](drafts-feedback.md).
An equivalent list refresh must preserve the operator's subsequent choice.
These examples illustrate the distinction.

```tsx
// Before: a fresh array can overwrite a manual choice.
useEffect(() => {
  if (open && preselectId != null) setSelected(preselectId);
}, [open, preselectId, files]);

// After: initialize once in the opening event.
function openComposer() {
  setSelected(preselectId ?? defaultId);
  setOpen(true);
}
const chosen = files.find((file) => file.id === selected);
```

For a parent-controlled dialog, the parent can key its draft by opening
session. Revalidate the chosen revision, plate and destination before sending.
If the revision disappears, require a valid choice before sending another
file. Open on A, choose B, refresh with equivalent records and check both the
visible choice and the file ID received by the command. Test reopening separately.

### External synchronization

Keep the effect at the boundary that owns the external system. Prove its
behavior through the consumer, including replacement and unmount.

- **URL normalization.** If the canonical path depends on a resolved collection,
  let the route owner replace only a differing URL. Check that Back restores the
  previous destination without a redirect loop or extra history entry.
- **Subscriptions and timers.** Register and release the same listener,
  observer or timer. Check that the old source stops updating the view.
  Use `useSyncExternalStore` for a subscribed snapshot.
- **Focus and layout.** Prefer the overlay's focus handling. If a target appears
  asynchronously, verify that focus reaches it without stealing focus the user
  moved elsewhere. Reserve pre-paint measurements for `useLayoutEffect` and
  verify the resulting placement.
- **Viewer resources.** Abort obsolete downloads, stop parsers and ignore late
  results. The owner that allocates a GPU resource releases it on replacement
  and unmount. A memoized value alone provides no cleanup. Switch files during
  loading and check that only the new result appears and old resources are
  released.

### Checking derived state

From `frontend/`, `pnpm lint` enforces the local
`anti-slop/no-effect-derived-state` rule. It rejects a single unconditional
copy such as the total above when only that effect writes the local state,
the setter stays local and explicit dependencies cover the inputs. Compute
the value during render. React's own checks can also flag the same effect.

For [Library controls](../../../../APP-MAP.md#first-tests-by-workflow),
read `savedViewsMenu` from the shell and close it in the control's handler.
TypeScript guards against restoring the removed `setSavedViewsOpen` setter.
Library renders `LibraryInspectorToggle` into `inspectorHost` with the same
state and action as the keyboard shortcut. Lint rejects an effect that
only broadcasts the retired `printstash:library-inspector-state` event.

Use `pnpm lint:effects` for a non-blocking review of those copies and less
certain cases such as guarded resets, other writers or incomplete dependencies.
It also flags direct `printstash:` window events that copy render values into
`detail`. Check the subscriber. Keep genuine external notifications and
let React controls read from a shared owner.
Check who owns the draft before changing a flagged transition. The rule skips
cleanup, deferred callbacks, function calls in guards or values, updater
functions and shared setters. Review `useLayoutEffect` separately.

`no-effect-parent-notice`, `no-effect-store-copy` and `no-effect-session-listener`
reject the other rows of the table. `stl-viewer.tsx` may report what its scene
loaded; [.oxlintrc.json](../../../../frontend/.oxlintrc.json) names the owners of
the session listener.

Run `pnpm exec vitest run tests/repo/no-effect-derived-state.test.ts
tests/repo/effect-owners.test.ts` to check the rules against the installed Oxlint.

## UI change checklist

- [ ] Compose existing primitives from `src/components/ui/` (button, card,
      modal, drawer, dropdown-menu, tabs, confirm-modal, empty-state, …).
      Never hand-roll an overlay.
- [ ] Semantic tokens only: `bg-primary` + `text-primary-foreground` pairs,
      `ring-ring`, named radius/type/z scales. No `[var(--…)]`, no
      `text-white` on primary, no `rounded-[6px]`, no `z-[60]`.
- [ ] Motion follows [DESIGN.md](../../../../DESIGN.md) and AGENTS.md hard rule 6.
      `duration-200` is a finding — it's `duration-fast`.
- [ ] New value needed? Add it as a token in `globals.css` +
      `tailwind.config.cjs`, never as a one-off.
- [ ] Check light and dark themes with the semantic tokens in `DESIGN.md`;
      keep action and foreground tokens paired.
- [ ] Provider/feature gating: disable unsupported actions from the API's
      capability flags; label beta storage providers as beta. Don't present roadmap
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

Run the [frontend lanes](../../run-tests/SKILL.md#run-the-selected-lanes) on the
affected files. For new or changed tests, use
[create-tests](../../create-tests/SKILL.md).

The frontend lints with **oxlint**, formats with **oxfmt**, and typechecks with the
**TypeScript 7 native compiler**. There is no ESLint and no prettier — do not
reintroduce them, and do not hand-format: run `pnpm format`.

`tools/oxlint/anti-slop/` extends the vendored
[anti-slop](https://github.com/dmmulroy/anti-slop) plugin with the local effect rule. The upstream rules reject
low-evidence typing: `unknown` in a contract, `as` chains, `Record<string,
unknown>` dictionaries, `typeof` narrowing instead of boundary parsing, and
`vi.mock` module mocks. When one fires, **fix the typing** — never add a cast, a
blanket `SAFETY:` comment, or a rule suppression to get past it. A `SAFETY:`
comment must state the specific checked invariant for that one site.

To see edits live: `:3000` is the prebuilt Docker image (no HMR) — run
`pnpm dev` on a spare port instead.
