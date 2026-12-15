# PrintStash — design system

Binding rules for the frontend's visual and motion language. Read this before
adding or restyling UI. Terms here are as binding as the domain language in
`CONTEXT.md`.

The system exists to stop drift: before it, the same button lived in a dozen
hand-typed variants and the same easing curve was retyped five slightly
different ways. **Reach for an existing token or primitive first; add a new one
only when nothing fits, and add it as a token, never as a one-off value.**

## Personality

PrintStash is a **productivity app** for working with a print library. Its
OpenDesign language is compact and technical: neutral surfaces, fine dividers,
square controls, and restrained blue for actions. Inter carries interface text;
JetBrains Mono is reserved for compact technical values and labels. Motion is
subtle, fast, and functional. It explains a change or confirms an action; it
never turns routine navigation into a performance.

## Tokens

Theme and motion tokens are CSS custom properties in `frontend/src/globals.css`,
mapped into Tailwind in `frontend/tailwind.config.cjs`. Shared depth and spring
curve tokens live in `frontend/packages/ui/src/motion.css` and its UI preset. Cursor tokens and their
named utilities share `frontend/packages/ui/src/cursors.css` (see Cursors below).
**Use the Tailwind class, not the raw
variable** — `bg-primary`, not `bg-[var(--primary)]`.

### Color

Interface colors have light and dark values; the image matte stays neutral in both themes so dark transparent previews remain visible. The base palette is `#F6F7F9` /
`#0C0F14`, panels are `#FFFFFF` / `#13171E`, and primary actions use
`#4D6F9B` in both themes. Neutral selection uses `#EEF0F3` in light and a
translucent white fill in dark. Use semantic tokens instead of hand-encoding a
theme swap so colors remain consistent throughout the application.

| Token | Use |
| --- | --- |
| `background` / `foreground` | Page base |
| `brand` / `brand-fold` | Encaje symbol and its folded face |
| `card` / `card-foreground` | Raised content surfaces |
| `popover` / `popover-foreground` | Floating panels: menus, pickers |
| `popover-hover` | Perceptible hover/focus fill for items inside floating panels |
| `muted` / `muted-foreground` | Recessed fills, secondary text |
| `primary` / `primary-foreground` | Primary action only. `primary-hover` for hover, `primary-soft` for focus/selection rings |
| `accent` / `accent-foreground` | Neutral hover/selected controls; use together without a colored border or ring |
| `destructive` / `destructive-foreground` | Error text, danger outlines and status badges |
| `destructive-action` / `destructive-action-foreground` | Filled destructive confirmation with a deep red background and white text |
| `success`, `warning` | Status only — never as decoration |
| `border`, `input`, `ring` | Edges and focus rings |
| `field-surface` | Text inputs and textareas |
| `surface-*`, `on-surface*`, `outline*` | The elevation scale, for multi-layer panels |
| `preview-image-matte` | A theme-independent neutral backing for transparent slicer preview images |

**Pair a background with its `-foreground`.** `bg-primary` takes
`text-primary-foreground`, which is white in both themes. Keep using the paired
token rather than hardcoding `text-white`, so future palette changes remain
safe.

Focus rings are `ring-ring`. A hardcoded `focus:ring-orange-500` is a bug: it
stays orange in the light theme.

### Action and selection colors

Primary actions and selected controls are deliberately different:

- A command that starts work (`Upload`, `Save`, `Send`) uses
  `bg-primary text-primary-foreground hover:bg-primary-hover` or the default
  `Button` variant.
- A control that represents current state (segmented option, view mode, active
  filter or selected tab) uses neutral `bg-accent text-accent-foreground`.
- Do not put `bg-primary text-primary-foreground` on selected controls. It gives
  navigation the same weight as a primary action.
- Do not add a colored border or ring to a filled selected control. Its neutral
  fill is the state indicator; outlines are reserved for keyboard focus via
  `focus-visible:ring-ring`.
- Use the shared `RadioOption` for visible single-choice groups in print
  forms. It provides a visible circular indicator and native arrow-key
  navigation.
- Use `OptionPicker` for data-driven lists that can grow, such as printers
  and revisions. Keep the search and scrollable choices inside the menu.
- Single-choice selects and picker buttons use `surface-container-high` with
  a transparent border at rest. Use the shared `dropdown-field` class on custom
  picker buttons. Keyboard focus uses the standard focus outline.
- Dropdowns open below their trigger when they fit. Open above when there is
  insufficient room below.
- Orange belongs to `warning` or explicitly tertiary/status content. It is not
  an action or selection color.

### Action hierarchy

The model detail inspector uses these action rules with the shared `Button`,
`DropdownMenu`, and toast primitives.

- One filled primary per surface, chosen by the next step rather than by
  position. In the model detail Print block, `Prepare print` is primary until
  a print is sent; after `Send now` or `Add to queue`, `Record result` becomes
  primary and `Prepare print` becomes outline. Both keep the same size, so the
  swap does not move the layout.
- An object shows at most two outline actions. The rest go in a `DropdownMenu`
  behind a `⋮` icon button labelled "More actions for …". A destructive item
  comes last, after a separator, with its label in `destructive`.
- Trailing glyphs carry meaning: a down chevron opens a menu, the external icon
  leaves PrintStash, and a right chevron navigates within the page.
- A disabled primary keeps its color at reduced opacity and states its reason
  as text beside it.
- A confirmation toast offers the next step as its action: `Record result ›`
  after sending, `View activity ›` after recording.

### Radius, type, elevation

- `--radius` gives buttons, inputs, selects, and segmented controls 6px corners
  through the default, small, and medium radius utilities. `--radius-popover`
  gives menus, floating lists, toasts, and dialogs 8px corners through the
  large radius utility. Library Model cards, Multipart Model cards and their
  loading cards use 6px corners. Panels and groups inside the Model inspector
  use 8px corners. Circular avatars, status dots, and count
  badges retain their shape. Every bordered box is rounded: panels and `Card`
  take `rounded-lg`, controls `rounded-md`; a repo test fails on a bordered
  class string or CSS rule without a radius.
- Hover and selection are different fills: hover is `bg-muted` (or a neutral
  lift on cards), selection is `bg-accent`, and the accent ring is reserved for
  the open (inspected) item.
- Page-header actions (Upload, New collection, Add printer, Refresh) carry a
  leading 16px icon so a row of them reads the same everywhere.
- One variant per role: Refresh and Retry are `outline` with the refresh icon
  (`size="sm"` in headers, `xs` inside a banner); Upload and Create are the
  primary `default`; Remove and Delete are `danger` (or `destructive` once
  confirmed); Cancel is `outline`; Discard is `ghost`. A failed read is an
  `ErrorState`, never a bespoke red box.
- Type ramp adds `text-2xs` (0.6875rem) and `text-3xs` (0.625rem) for the mono
  label style. No `text-[11px]`.
- Text a person reads to decide something — field labels, values, status words,
  estimate sources, empty-state guidance — is at least `text-sm`, including
  in inspectors and detail panels. `text-muted-foreground` is for that secondary
  layer at `text-sm` or larger; reserve `text-xs` muted for counts, timestamps
  beside a larger value and keyboard hints. Check both themes at 1920×1080.
- Show a measured or stored number at the precision a person decides with,
  never at its storage precision: electricity through `lib/electricity.ts`
  (see Charts and electricity), a stored rate with only the digits it has
  (`0.25 / kWh`, not `0.250000`), and money in its currency's minor unit.
  Format through `formatNumber`; a raw string from the API is not display
  text.
- Layering uses the named scale: `z-dropdown` (50) for menus and popovers,
  `z-overlay` (100) for modals and drawers. No arbitrary `z-[60]`.

## Layout

On desktop, a 53px rail keeps primary destinations visible beside the work
area. A compact header carries search and global actions; the library retains
its resizable collection panel. On narrow screens a bottom navigation and its
More drawer replace the rail. Labels remain available to assistive technology
for icon-only destinations, and keyboard focus is always visible. Settings has a
permanent rail shortcut. On an open Settings page it restores the Settings sidebar
without changing the selected subsection; on another page it opens Settings.
Collections leaves the Favorites filter before displaying the Library.

A page is either a **document** or a **surface**, and the choice is not a matter
of taste.

- **Documents** — a heading plus cards, forms, or charts: Printers, Statistics,
  Profiles, Settings, printer detail. These compose
  `PageContainer` (`components/ui/page-container.tsx`), which owns the scroll
  container, the padding, the mobile bottom-nav clearance, and **one** content
  width: the full available work area, with 24px desktop padding. There is no second width to choose from, and no
  page may hand-roll its own scroll container. The approved workbench keeps
  document pages aligned to the same full-width frame on large monitors.
- **Surfaces** — the vault grid, model detail's split pane, the public share
  page. These own the whole viewport and do not use `PageContainer`. A grid of
  print models *should* use every pixel of a farm monitor.
- **Search results** are a browsing surface too. Keep the result grid at the
  surface width, put everyday filters and view controls beside the results, and
  let each result carry its own visual boundary. Do not wrap the grid in a
  document-width card or hide result-type controls behind a disclosure.
- **Prose** — long-form reading (document detail) uses
  `<PageContainer width="prose">` (`max-w-4xl`), a reading measure.

Adding a page means picking one of these three. If a new page seems to need a
fourth width, it doesn't — pick the closest and move on.

A document page opens with `PageHeader` (`components/ui/page-header.tsx`):
title, optional description, optional actions on the right. Do not hand-write
that row.

**Every page has exactly one `<h1>`, and it is the thing the page is about** —
the collection name on the vault, the printer's name on printer detail, the
page title elsewhere. `PageHeader` provides it. The two detail views whose
title carries inline metadata (printer detail's provider/beta badges, model
detail) render their own `<h1>` instead of composing `PageHeader`; that is the
only sanctioned exception, and it does not license a third heading style.

Printer detail tabs compose the printer workbench (`printer-detail.css`):
columns of framed sections, each a `printer-desk-section` whose
`printer-desk-heading` row carries the `h2` on the left and, on the right,
the section's state and its controls. The state in a heading is a 6px dot and
a muted word (`● Live`, `● Connected`), never a filled `Badge`. Controls in a
heading are compact: a time window is a `RangeSegments` group (`1h 24h 7d`),
other choices an inline label beside a `dropdown-field` select at `h-8`, and
actions an `xs` outline button. Telemetry places the printer history across
the top, then the outlet's readings beside the outlet, tariff and alert setup
in one framed column. A feature panel shown in a tab is never a `Card` that
nests other `Card`s; sub-features are further sections in the same column.

Fleet cards show printer status, work, and connection details. The Manage
printers tab groups connection settings and removal next to the device name,
address, and status. Removal opens the shared confirmation for that device.

### Charts and electricity

Statistics, cost reports and the printer show the same readings, so they draw
them one way. Change a chart or an energy figure in its owner, never in one
screen; `tests/repo/chart-and-electricity-consistency.test.ts` fails a chart or
a figure that bypasses them.

- **Electricity** reads through `src/lib/electricity.ts` only: power in watts
  with one decimal (`9.0 W`), energy in kilowatt-hours with three (`48.320
  kWh`), whether it is a live counter, a print's consumption or a report
  total. Units, digits and mW/mWh conversions live there; no screen appends
  `kWh` or divides by 1,000,000 itself, and no locale carries a unit.
- **Chart style** comes from `src/lib/chart-style.ts`: `CHART_GRID` (faint
  horizontal guides, no axis lines or tick marks), `CHART_TICK` (12px mono
  labels), `valueAxis` (round ticks from zero, the unit written once on the
  top tick, a gutter as wide as the longest label), 2px lines
  (`CHART_STROKE_WIDTH`), `CHART_LINE_CURSOR` (a dashed rule) or
  `CHART_BAR_CURSOR` (a faint column), `CHART_REFERENCE` (a dashed level such
  as an average), and `activeDot` (a dot ringed in the card colour).
- **Columns** have a 4px rounded cap, square at the baseline
  (`CHART_COLUMN_RADIUS`), are at most 48px wide (`CHART_COLUMN_MAX`) and
  leave `CHART_COLUMN_GAP` of each bucket as air; stacked segments part with
  a 2px card-coloured gap (`CHART_STACK_GAP`). Only the peak and the latest
  column print their reading on the cap. A bucket still running is striped
  (`ChartHatch`) and named in the legend as a total so far.
- **The palette** (`--chart-1`…`--chart-5`, `--chart-neutral`) is stepped
  per theme: each slot sits in one lightness band, clears 3:1 on the card,
  and stays apart from its neighbours under colour blindness. Validate a
  change to it in both themes before shipping.
- **Chart parts** come from `src/components/ui/chart.tsx`: `ChartFill` under
  a single series (overlapping series stay as lines), `ChartHatch`,
  `SeriesKey`, `ChartLegend`, and `ChartTooltipCard` with one
  `ChartTooltipRow` per series.
- **Ranked lists** put each name on a band as long as its share of the
  leader (`RankBand`), deepening towards its end, with the reading after it;
  a group without a name draws on the neutral and ranks last. A meter for a
  fraction (`MeasureBar`) runs on a light step of its own colour.
- **Panels** frame their body with one 16px inset that lines up with the
  title. A strip of figures that is a panel's whole body runs edge to edge,
  each figure carrying that inset. Nothing nests a bordered card inside a
  panel.
- A metric reads as a tile: a colour key and the name in `text-xs` muted, the
  latest value at `text-2xl` semibold with `tabular-nums`, its time in
  `text-xs` muted, then the chart.
- A headline figure (`Figure`) names itself in `text-sm` muted and sets its
  number in Inter semibold with proportional figures (`text-3xl`, or
  `text-2xl` in a strip), the unit smaller and muted. The change against the
  period before always sits on its own line under the number. A reading in a
  list or column stays in mono with tabular figures. Tiles in one section split with a 1px rule.
  A chart with several series puts each series' latest value in its legend.
- A figure panel with a calendar series draws its days under the reading as
  a `TrendChart` with `height="fill"`, so the chart takes the room the row
  gives it instead of leaving a gap. A figure without one shows the counts
  behind it (such as reprinted of printed Models) right under the reading.
- A panel whose window holds nothing says so in a sentence, names its clock
  and window, and links to where the missing records are added. An amount the
  report cannot settle reads as a muted "—", never "Unknown".
- Dashboards switch with the framed `TabBar`, each tab carrying its panel
  count. A long dashboard draws its panels in batches as the reader scrolls
  (`RevealMore`), never behind a pager.
- A missing period breaks the line; it is never bridged or drawn as zero.

### Framed work surfaces

Primary settings sections and the current state needed to use them stay visible.
Lists a person needs to act on, such as scheduled revisions or a calendar's
daily rates, are listed outright; a chevron toggle never hides them.
Do not put a whole feature, its enable control, or its safety status inside a
`details` dropdown. Use disclosure only for genuinely optional supporting
information; when several technical views need separation, use the existing
`TabBar` and keep the everyday controls outside the tabs. Prefer aligned text
for a small set of related status values instead of a row of decorative badges.
For current storage, lead with the provider and one active safety state. Keep
paths readable but secondary; explain migration in its workflow, not in the
status card. Model similarity is opened from the Model actions menu. The library-wide Similar
models page, New collection and Select actions stay visible beside Filters in
the library toolbar. On narrow panes, the actions wrap within the same toolbar.
Keep these actions out of the sidebar and global header. Keep Overview, Files, Print, and Activity in one row, with horizontal scrolling only when their labels cannot fit. Show print settings and costing within Print. Keep the first applicable print action with its state in Overview.
Async settings cards keep their header and reserve the shape of their content
with skeletons until initial reads settle. Do not expose a partial form whose
provider fields appear later. Remote storage uses the same visible category and
provider choices as Move Vault storage; keep selected state and field framing
consistent between the two flows.
Collection tree counts describe the whole branch, including child collections.
Keep count badges visible at the default sidebar width and truncate long names
before allowing a badge to slide outside the viewport.
Show storage capacity summaries and editable limits in human units such as MB
or GB. Convert edits to bytes at the API boundary. Keep precise B/KB values
only where a small file's exact size helps a technical task.
Format stored durations as hours and minutes in filter summaries; keep the input
unit explicit wherever users enter a number.

Dense document workflows such as Profiles and Pending Imports use a
shared visual grammar (Settings has its own, described under Settings below): **one framed work surface**, not a collection of loose
status cards. The frame keeps controls, context, rows, loading, and empty states
visually attached to the same task.

Compose the pattern from existing primitives:

1. Start with `Card className="overflow-hidden"` below the `PageHeader`.
2. Put local tabs, filters, and batch actions in a compact toolbar using
   `border-b bg-muted/30 p-3`. `TabBar` uses an inset background frame and
   neutral `accent` for the active state; commands remain regular `Button` variants.
3. Introduce the current section with `border-b px-4 py-4 sm:px-5`, a square
   `h-8 w-8 rounded-md bg-muted` icon anchor, a `text-sm font-semibold` title,
   and a `text-xs text-muted-foreground` description.
4. Render related records as dense rows inside that frame, separated by
   `divide-y divide-border`. A row may use a small state icon, primary text,
   compact metadata, a status badge, and contextual actions aligned right.
5. Keep loading skeletons and empty states inside the same frame. The surface
   must not disappear or change width when its data state changes.

The frame is the main elevation boundary. Do not wrap every queue row, setting,
or result in another shadowed `Card`; that creates a generic card feed and loses
the app's compact tool-panel hierarchy. Nested bordered groups are appropriate
only when they represent a real sub-form, table, or independently editable
unit.

Use mono uppercase micro-labels for technical fields and table-like headers,
not for primary titles or prose. Keep primary blue for actions that start work;
status and selection use their semantic tokens. On narrow screens, rows stack
into a readable content band and a separate action band. Text gets `min-w-0`
and may wrap; actions must remain reachable without horizontal scrolling.

### Model detail inspector

The model detail inspector is a tool panel, not a document. Its Overview never
renders as loose `h2` headings followed by paragraphs; that reads as a Markdown
file. Compose it from these blocks, in this order, using the shared parts in
`components/model-detail/inspector-section.tsx`:

1. **Current revision** — a full-width `InspectorSection`. The first row
   holds the revision link, its outline status badge with a dot, and the muted
   word `Recommended` when applicable. A `PropertyList` shows the last print,
   material, estimate and its source, a link to multi-plate estimates, and the
   upload date. The equal-width footer actions are `Record result` and
   `Prepare print`. Print's section row places `Prepare print` at the right edge.
2. **Model details** and **Source and license** — stacked at the default
   inspector width and side-by-side from the `@2xl` container width when the Model
   has no description to show. With a description, both sections stack. Each
   body is a `PropertyList`: rows of a fixed label column and a value column,
   separated by `divide-y divide-border`. Edit details is in the section header.
   Source details is a navigation row. A missing value keeps its row and shows
   the action that fills it (`Add description`, `Add source link`) instead of
   removing the row.

Inspector rules:

- Labels in inspectors are `text-sm text-muted-foreground` Inter; values are
  `text-sm` foreground. Mono uppercase micro-labels stay in technical tables.
- A populated Model description uses the inspector width beneath its label,
  with a maximum line length of 65 characters.
  Markdown headings inside it never exceed `text-sm font-semibold`, and a
  description equal to the Model name is not shown.
- An external link always shows its destination name and the external icon; an
  internal navigation is a button in the header bar. Never place the two side
  by side with the same styling.
- Use intentional section headers, never `details` disclosure triangles, for
  print setup, file facts or per-file details.
- Status words are text badges. A star means "favorite Model" only; the
  recommended revision is the word `Recommended`.

## Cursors

Ordinary web actions and unavailable controls use the arrow cursor.
The shared policy in `frontend/packages/ui/src/cursors.css` owns
`--cursor-action` and `--cursor-disabled`, and is imported by both the app and
the UI package's stylesheet. Native buttons, links, disclosure controls and ARIA
widgets receive it automatically, including their icon and label content.

Use `cursor-action` for clickable labels or cards that need an explicit
affordance and `cursor-disabled` for unavailable custom surfaces. Never add
`cursor-pointer`, `cursor-default`, `cursor-not-allowed`, or inline equivalents
in a component. Disabled labels follow their contained control. Keep text
editing, drag (`cursor-grab`/`cursor-grabbing`) and resize cursors where those
operations actually apply. The source guard and browser hover suite prevent
ordinary action cursors from drifting between components.

## Motion

### Curves and durations — the only ones that exist

```css
--ease-out:    cubic-bezier(0.16, 1, 0.3, 1);     /* the house curve */
--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1);   /* on-screen movement only */
--ease-dock:   cubic-bezier(0.333333, 0, 0.666667, 1); /* dock and card reflow */
--duration-press: 150ms;
--duration-fast:  200ms;
--duration-slow:  300ms;
/* Loading preview handoffs preserve the existing card surface. */
--ease-library-enter: cubic-bezier(0.2, 0.6, 0.35, 1);
--duration-library-enter: 240ms;
--scale-content-enter: 0.98;
/* --ease-content-settle is the sampled curve in packages/ui/src/motion.css. */
```

Use related behaviors: edge movement for drawers, stationary opacity handoffs
for section changes and loading surfaces, and a clipped row reveal when
child-collection space changes. Do not invent
new directions, bounce, cascades, or text crossfades for individual features.

Collections, Search, Pending, Saved views and Settings use one shell
sidebar and one persisted width (`--workbench-sidebar-width`, 320px by default,
resizable down to the measured Collections header width and up to 520px).
The model inspector has its own width and preview-height preferences.
Section navigation preserves the sidebar's open state, boundary and workspace
position. Settings navigation occupies this frame rather than adding another column.
The border and background belong to the stationary shell, outside animated content.

Model detail tabs, Settings sections and Upload modes share
`useContentReveal`: content commits at its natural size with one visible, stationary opacity
0.55→1 handoff over the library timing (240ms). No zoom, slide or spring changes
text or card size. Rapid selections inherit the current opacity. Initial mount
and data refreshes do not replay section motion. The frame remains mounted;
reduced motion makes selection immediate and static. Tab press feedback begins
on pointer-down and underline feedback stays local.

Library, advanced Search, Pending and Settings main destinations use this
same stationary reveal. Sidebar mode changes reveal their inner content, leaving
the boundary and width stationary. The route outlet waits for its lazy content.
Ordinary Search opens the sidebar and filters the displayed Library in place:
opening it never changes the collection or grid being shown. The current
collection is the search scope, and a two-way scope switch in the sidebar widens
it to the whole library and back. On phones its field appears above the same
results. Favorites is a reversible Library
filter that preserves the query, sidebar, toolbar and card layout, not another
sidebar mode or main destination. AI and image search retain their explicit tools.

Library Filters uses an anchored, nonmodal picker beside the toolbar. Search
matches category names and values; categories lead to selectable values in the
same panel. The category list opens with quick filters that toggle in place
(Favorites as a `Switch`, two-state filters as Any/Yes/No toggles), then groups
the remaining categories under mono micro-labels with one icon per category and
a summary of what each is set to. Selections update the URL and results immediately, remain visible as
removable chips, and survive reloads. Reset in the picker preserves the folder,
keyword query and view. Keep loading, retry and empty states inside the picker;
Escape and the close button return focus to Filters.

A plain click on a Library card opens the inspector. The card's hover or focus
corner action and the inspector header share one expand icon for the full page.
Card overlays stay compact so the Model remains visible; touch enlarges their hit
area without enlarging the mark.

Model context menus show the Model name once above concise, icon-led actions:
Open page, Model details, Favorites and tags. Details uses the existing inspector;
tags respects edit permissions. Pointer menus anchor at the click and keyboard
menus anchor to the card; Escape returns focus to its link.

URL parameters that only open a dialog over the Library (`upload`,
`newCollection`) are not part of the displayed destination: opening or closing
those dialogs never replays card or thumbnail entrances.

Library cards use a stationary opacity 0.2→1 reveal over
`--duration-library-enter` (240ms). The actual card owns this entrance after it
mounts, including first load and cached navigation; an animated placeholder or
ancestor is not proof that the card entered. Reused cards reveal when their
displayed canonical destination changes. Lists reveal together. Back/Forward and
filters follow the same behavior. There is no scale, spring or cascade.
Interruptions continue from the visible opacity, including development effect
replays; at 99% opacity the next destination starts a fresh entrance. Pane reflow,
background refreshes and virtual rows mounted after the entrance window do not
replay navigation. Newly decoded images crossfade inside fixed preview frames;
cached images stay decoded. Reduced motion keeps cards opaque and immediate.
Readiness holds the starting opacity for a painted frame before fading, so a
cached render cannot consume the entrance before displaying its cards. There is
no cover waiting for all sibling images and controls remain interactive.
Loading cards and populated cards share geometry. Reserve a subcollection strip
only for known children on initial load. During navigation, the displayed
snapshot retains its layout until the destination commits; a pending lookup
never borrows the root collection count or inserts space above existing cards.
When a committed collection changes whether child collections exist,
`LibraryCollectionsRegion` commits the new layout once, translates the following
Model content from its previous position, and clips the child row over the library
timing. Child-grid column measurements settle before the motion starts on the
next frame. No per-frame height or grid-track layout runs while new cards render.
The Model grid follows that row rather than jumping to its final position. The outgoing row stays clipped and inert until the transition ends;
reversals retarget from its visible height. Initial loading and reduced motion
remain immediate. The disclosure never scales the cards or duplicates the
outgoing Model grid.
If collection
metadata moves the destination grid, cards continue from visible placeholder
positions; reduced motion omits that translation. Missing-preview icons appear
only for missing or failed assets. Counts update in place without motion.

The Library model inspector is a solid, non-modal surface docked to the right.
It enters from beyond that edge and returns along the same path, including on
mobile. It uses the shared dock curve over the fast timing, sampled into
compositor keyframes so preview initialization does not drive its frame loop.
Reversing open/close preserves its current displacement and velocity.
Hide only when the motion reaches the closed position. Switching Models keeps the
panel stationary. Closed panels become inert immediately. Closing details returns
focus to the opener, the inspected Model card if it was remounted, or the Details button.

Model details captures visible card positions before the dock changes layout.
The grid and dock agree on their fitted width before the slide. Finishing
the slide enables editing and the preview without refitting the grid.
Nearby cards on the same row ease into place. On close, cards that wrap or move
farther slide a short distance into their destination cells. Cards entering the
viewport also slide and fade in, even when the column count stays the same.
These movements run alongside the departing pane.

The Collections sidebar uses a workspace slide. Its shell edge and the
workspace move together, with card tracks held for the duration of the slide.
The grid fits the final workspace width once the sidebar settles.
The collapsed Collections strip limits cards to its current column count.
The inner outliner keeps its intrinsic width, clipped and anchored to the moving edge.
Retain the outliner DOM, filter, expansion and scroll state while closed; make it
inert immediately and hide its contents only at rest. Drag resizing remains 1:1,
initial page layout does not replay entry, and reduced motion settles immediately.
Local sidebar tool changes use `useContentReveal` with the press timing: stationary
geometry with opacity 0.55→1 over 150ms, so switching tools feels immediate.
Cross-route navigation keeps the sidebar static.
Reduced motion makes these reveals immediate.

Source, History and Similar loading states use quiet row placeholders aligned to
their content. Delay placeholders by 200 ms to avoid flashing on fast reads; cached
content remains visible during background reads. Real content appears fully opaque
as soon as it is ready; only the placeholder cover clears over the 150 ms press
timing. Reserve the section footprint, and omit pulse or spatial movement.

Mobile drawers use the same sampled settle profile over the slow timing token;
their presence timer matches that timing. Floating menus and modals use the same
0.98 depth range with a brief opacity handoff.

In Tailwind: `ease-out`, `ease-in-out`, `ease-settle`, `duration-press|fast|slow`.

**Never type a raw duration or cubic-bezier into a component.** `duration-200`
is a finding — it is `duration-fast`. This is the single rule that keeps the
system from re-fragmenting.

Choosing:

| Situation | Curve | Duration |
| --- | --- | --- |
| Entering or exiting (modal, menu, panel, toast) | `ease-out` | `fast` |
| Content/section handoff | `ease-library-enter` | `duration-library-enter` (240ms) |
| Press feedback | `ease-out` | `press` |
| Hover, color change | default | `press` |
| Constant motion (progress fill) | `linear` | n/a |
| Image/content fade-in | `ease-out` | `slow` |

`ease-in` is never correct on UI — it starts slow, delaying exactly the moment
the user is watching. **Nothing in the app may exceed 300ms.**
The decorative sign-in build-plate print is the duration exception. It plays
once over 18.95 seconds, is non-interactive, and shows the filled layers,
top infill, and parked nozzle under reduced motion. First-run setup shows the
finished print.
The Printers routing graph is the second exception: while a printer is printing, the
edges leading to it flow (`stroke-dashoffset`, 0.9 s linear loop) and its station
pulses a success-colored outline (`opacity`, 2.4 s loop). Both are non-interactive,
run only for printing printers, and under reduced motion the edge turns solid and the
outline stays static.

### Rules

1. **Animate `transform` and `opacity` only.** Animating `width`, `height`,
   `top`, or `margin` triggers layout on every frame. Progress bars use
   `transform: scaleX()`, not `width`. The Collections shell is an explicit exception:
   its width animation moves the workspace edge while the Library's card tracks stay fixed.
   Child-collection disclosure uses a bounded clip-path for the row and a
   compositor translation for the Model content, with one layout commit. The
   sign-in build-plate print updates the active SVG path geometry so the tip
   and nozzle share the same endpoint.
2. **`transition-all` is banned.** It animates properties you did not intend,
   off the GPU. List them: `transition-[background-color,border-color,transform]`.
   The count in `frontend/src/` must stay at zero.
3. **Never scale from 0.** Nothing in the real world appears from nothing.
   Floating entrances start at `scale-content-enter` + `opacity: 0`; section
   content retains its natural size and reveals from `opacity-content-enter`.
4. **Floating panels scale from their trigger**, not their center — a menu opened
   from the top-right corner grows out of that corner
   (`transform-origin: top right`). Modals are the exception: they are centered,
   so `transform-origin: center` is correct there.
5. **Retarget from the current presentation.** Interactive drawer
   springs preserve both position and velocity. Section reveals preserve opacity.
   Never restart a spring from its
   initial state or lock input while it runs. Non-gesture CSS transitions retarget
   from the current computed value.
6. **Enter and exit are symmetric.** An overlay that keyframes in and then
   vanishes in one frame on close is a bug (`useMountTransition` exists to
   prevent exactly this).

   Its `exitMs` argument and the panel's `duration-*` class are two halves of
   one animation living in two languages, and nothing type-checks them against
   each other. **If the timer is shorter than the transition, the panel is torn
   out of the DOM mid-animation and the close visibly snaps** — the exact bug the
   primitive exists to prevent. Always pass a `DURATION` constant from
   `lib/overlay.ts` and match it to the class the panel actually uses:
   `DURATION.press` ↔ `duration-press`, `DURATION.fast` ↔ `duration-fast`.
7. **High-frequency actions do not replay page motion.** Library, Search, Pending, Favorites and
   Settings destination changes are the scoped workbench exception described
   above. Other route navigation stays immediate. Typing, query changes and data
   updates never animate the whole page.
   Commit a folder's description with its browsing result, so it cannot arrive
   afterward and push the cards down. Clamp long descriptions before the first
   paint. Cached library thumbnails stay visible when their cards remount.
8. **Press feedback on anything pressable**: `active:scale-[0.98]` (cards use
   `0.99`) over `duration-press`. `Button` already does this.

### Reduced motion

`@media (prefers-reduced-motion: reduce)` in `globals.css` removes section and
card movement. Native spring hooks settle immediately. Loading surfaces may retain
brief opacity feedback; selection, focus and active states remain immediate.
Match the full animation selector's specificity, and gate hover-only motion behind
`@media (hover: hover)`.

### Entrance utilities

| Class | Use |
| --- | --- |
| `animate-card-in`, `animate-card-arrive`, `folder-in-forward`, `folder-in-back` | Stationary opacity-only card/result entrance over `press` |
| `animate-panel-in` | Shared opaque depth settle for newly inserted section content; use the hook for persistent, interruptible section bodies |
| `pop-in` | Floating panels, from the shared 0.98 scale with brief opacity feedback |
| `slide-up`, `slide-in-left`, `pane-in` | Compatibility names for the same content settle; no directional movement |
| `animate-count-up`, `animate-count-down` | Compatibility names; counts update without animation |
| `stagger-children` | Compatibility name; children now arrive together without delay |

Do not combine a section hook with entrance utilities on its nested content.
Actual drawers use the shared edge motion, not an entrance utility.

**Entrance classes live only for their entrance.** The Library grid is
virtualized: rows and cards mount again whenever the grid reflows (the pane or
a column count changes) or scrolls back into view. An `animate-card-arrive`
class left in place replays on each mount. Apply it through `useEntranceWindow`
(`lib/entrance-window.ts`), which releases the class once its entrance has played.
Navigation uses the persistent surface reveal instead of child entrance classes.

The Library details panel (`.library-model-inspector`) is one panel for every
Model it shows: it eases in 12px from its edge on open (`fast`), leaves the
same way on close (`press`, kept mounted by `useMountTransition`), and swaps
its contents in place with a `fade-in` when pointed at another Model.

## Primitives

In `frontend/src/components/ui/`. **Compose these — do not rebuild them.** Every
bespoke overlay reintroduces the same four bugs (no focus trap, no Escape, no
scroll lock, no exit animation).

**Browser-native dialogs are banned.** Never call `window.prompt`,
`window.alert`, or `window.confirm`. They bypass PrintStash styling, focus,
motion, accessibility, and error handling. Compose `Modal`, `ConfirmModal`, or
another `components/ui/` primitive instead. CI scans frontend source and keeps
these calls at zero.

| Primitive | Gives you |
| --- | --- |
| `PageContainer` | The standard page frame: scroll container, padding, bottom-nav clearance, the one content width |
| `PageHeader` | The page's heading row: the single `<h1>`, description, right-aligned actions. Stacks on mobile |
| `Button` | All variants/sizes, press feedback, `loading` state. Style buttons *only* through `buttonVariants` |
| `ModalShell` / `Modal` | Portal, focus trap + restore, Escape, scroll lock, symmetric enter/exit |
| `Drawer` | The above, sliding from an edge, interruptible mid-flight |
| `DropdownMenu` | Origin-aware scale/fade, outside-`pointerdown` dismiss, Escape refocuses trigger, arrow-key roving |
| `TabBar` | ARIA `tablist`, arrow-key nav. `variant="framed"` is the one tab look (inset frame, neutral `accent` active fill, fades when clipped); pass only layout classes |
| `ErrorState` | The one failed-read block: alert icon, message, optional actions and a Retry outline button. Never pair it with a toast |
| `FormField` | Label, control, hint and the error line under the control. Required fields carry no mark; optional ones say "(optional)" via `optional`. Use `useFormValidation` + `FieldErrors` for submit-time validation: forms are `noValidate` and never show the browser bubble |
| `PasswordToggle` | The show/hide button inside every password field |
| `Switch` | Settings toggle with a pill 38×22 track and written On/Off states |
| `Checkbox` | Form options and selection with an outlined square, a checkmark on a neutral fill when selected, and a visible keyboard ring |
| `Input`, `Spinner`, `EmptyState`, `Card`, `Skeleton` | Token-correct defaults |
| `Badge` | A filled label for counts and kinds. Its `success` and `warning` fills are loud; a state word uses `Chip` in rows and cards, or a dot and a word in a section heading |
| `Chip` | The state word on rows and cards: a hairline outline on the card fill, 6px corners, a 6px dot (or a 12px outline icon) in the state colour and the word in body text. Only the mark is coloured; `neutral` has a grey dot and no meaning, `success` / `warning` / `destructive` mark state. Use it for every state word on cards and lists (revision status, multipart part readiness, lots, shipments) instead of a new pill |

Use the shared `Checkbox` for form options in dialogs. Include the visible
text in its label so the full row is clickable. Verify the box, checkmark, and
keyboard focus in both themes.

`Button` variants: `default` is the one filled primary action of a group,
`outline` every other action, and `danger` an irreversible action offered
beside ordinary ones (neutral outline, label in `destructive`). The filled
`destructive` variant is reserved for the confirm button inside a destructive
dialog. Buttons carry text, not decorative leading icons, and are never
uppercase. Retry is always `outline`, a destructive action outside a
confirmation is always `danger`, and size comes only from the `size` variant —
no height classes on a `Button`. A setting that is on or off is a `Switch`; a
choice inside a form is a `Checkbox` or `RadioOption`.

Use `ConfirmModal` for a warning that asks the user to approve an action. The
compact dialog puts the consequence below its question, with Cancel followed by
the named action in the footer. Cancel receives keyboard focus and the dialog
stays open while a submitted action is pending. Use the filled destructive
button for removal, loss of work, or an explicit safety override. Use the
primary button for confirmations that enable, enroll, restart, or review.
Check the label, border and focus indicator in both themes. The filled
destructive action keeps its white label when hovered, and Cancel uses the
same visible border token as a field.
Confirmations that need a field use the same dialog with the standard inputs.
Warnings with multiple outcomes use the confirmation variant of `Modal` with
their actions in the footer.

**Settings** composes one more layer from `frontend/src/components/`:
`settings-card.tsx` (`SettingsCard`, `SettingsGroupHead`, `SettingsSwitch`,
`SettingsSegmented`, `SettingsChoiceCards`, `SettingsRowMenu`, `SettingsScope`,
`SettingsEmptyRow`, `SettingsNotice`, `SettingsStatus`), `settings-nav.tsx`,
`settings-toc.tsx` and `settings-controls.ts` (`SETTINGS_BUTTON_PRIMARY`,
`SETTINGS_BUTTON`, `SETTINGS_BUTTON_DANGER`, `SETTINGS_FIELD`). A Settings panel
uses these instead of its own header, toggle, callout, status or button classes.

Settings is the exception to the single framed surface: it is a stack of groups.
A group is a `SettingsGroupHead` (title, one line of description, actions) above
a light `rounded-lg` box that holds only rows, so the box has no header rule and
no icon tile. Rows place label and help on the left and the control on the right
(`settings-preference-row`); lists use `settings-list-row` or a table with a
header row. Per row there is at most one visible outline action; the rest go in
a `SettingsRowMenu` (`⋯`), destructive last. An empty list is one
`SettingsEmptyRow`, not a dashed illustration. Irreversible actions sit in their
own group titled "Danger zone" (`tone="danger"`). Dependent controls dim when
their master switch is off.

Navigation is one grouped list (Vault, Library, Integrations, This browser,
System) rendered by `SettingsNav`: in the workbench sidebar when it shows
Settings, otherwise as an in-page rail with a way back to the Library, the
account and a filter over section names. Phones keep the tab bar. A section with
three or more groups also shows `SettingsToc` ("On this page") on wide screens.
Where a setting applies is a `SettingsScope` badge: "This browser" or "Whole
Vault". Choices that are visible and few use `SettingsSegmented` (short labels)
or `SettingsChoiceCards` (a line of detail each); Theme uses the pictured tiles.
Controls are 6px (`--radius`), body text is `text-sm`, statuses are a dot plus
plain text, and badges are neutral pills.

**Single-choice dropdowns are native `<select>`.** `globals.css` gives every
`<select>` without `multiple`/`size` the customizable-select menu (`appearance:
base-select`): the same square popover, 12px rows, neutral hover and trailing
check as `DropdownMenu`, plus a muted chevron on the trigger. Style the trigger
with size and border classes only; do not add `appearance: none`, a hand-drawn
chevron or a custom listbox. Browsers without customizable select show their
native list. Use `DropdownMenu` for actions or rich rows, not to re-implement a
plain value choice.

Supporting hooks in `frontend/src/lib/`:

- `useMountTransition(open, exitMs)` — keeps a node mounted through its exit
  animation. This is what makes close animations possible at all.
- `useOverlayBehavior(...)` — focus trap, Escape, scroll lock, focus restore.
- `useComboboxNav(...)` — listbox ARIA + arrow-key highlight for tag and
  category pickers.

## Checklist for new UI

0. A new page composes `PageContainer` unless it is a full-bleed surface. No
   hand-rolled scroll container, no new content width.
1. Semantic color tokens, paired with their `-foreground`. No `dark:` color
   hand-encoding, no arbitrary `[var(--…)]`.
2. Durations and curves from the token scale. No raw `duration-200`, no
   hand-typed cubic-bezier.
3. Transform/opacity only. No `transition-all`. Explicit property lists.
4. Overlays compose `Modal`/`Drawer`/`DropdownMenu` — never hand-rolled.
   Browser-native `prompt`/`alert`/`confirm` calls also stay at zero.
5. Pressable things have press feedback; focusable things have a `ring-ring`
   focus ring.
6. New movement is registered in the reduced-motion block, at matching
   specificity.
7. Nothing over 300ms. Nothing bounces.
8. Dense workflows use one framed work surface. Related rows share its frame,
   and loading and empty states remain inside it instead of becoming loose page
   content.
