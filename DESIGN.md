# PrintStash — design system

These rules bind the frontend. Use the names in `CONTEXT.md`. Start with the
operator’s next decision. Show the fact that drives it, what that fact covers
and the action available here.

PrintStash is a compact workspace for a print library and a fleet. Use neutral
surfaces, fine dividers, modest corners and blue for the primary command.
Keep routine navigation immediate.

## Shared owners

Paths below start in `frontend/`. Compose `src/components/ui/` first. Many
entries re-export `@printstash/ui`. Change their shared implementation in
`packages/ui/src/components/`. Keep feature meaning, data and permissions with
the feature. Add a reusable token or primitive only when none fits.

- Use named utilities from `src/globals.css`, `tailwind.config.cjs`,
  `packages/ui/src/motion.css`, `packages/ui/src/cursors.css` and the UI preset.
  Define both themes at the owner. Never copy a palette value into a screen.
- Tierra is the only palette. `src/globals.css` defines its `--tierra-*`
  primitives once, and each role picks a step per theme or names another
  role. Screens use roles only: no hex, `rgb()`, `bg-white`, `bg-black` or
  primitive. Colours that are data stay with their owner and are listed in
  the design guard: filament swatches, slicer feature colours and the
  generated thumbnail looks.
- `primary` is ink, near-black in light and near-white in dark. `ring` and
  `chart-1` share the Tierra blue. `chart-5` is the destructive terracotta,
  so a failure reads alike everywhere. Name chart colours by slot
  (`bg-chart-1`…`bg-chart-5`), never by hue.
- A renderer that cannot read CSS takes roles through
  `src/lib/theme-tokens.ts`: `--scene-*` colours 3D scenes and the toolpath
  height ramp. A nested theme preview sets `data-preview-theme`.
- Pair `background`, `card`, `popover`, `muted`, `primary`, `accent` and
  `destructive-action` with their foregrounds. Use `surface-*`, `on-surface*`
  and `outline*` for layers. Reserve `brand` and `brand-fold` for the mark. Keep
  `preview-image-matte` neutral across themes.
- Text and choice fields look alike everywhere: `field-surface` fills them and
  `field-edge` draws their edge. Take both from `inputClasses` or
  `dropdown-field`. An input inside a composite field stays transparent.
- The queue map keeps its text at reading size. It grows with the printers up to
  a limit and scrolls after that. It never shrinks to fit them.
- Hover uses `bg-muted`, a text lift on tabs or `bg-popover-hover` in a menu.
  Selection uses
  `bg-accent text-accent-foreground`. Keep selected controls free of colored
  outlines. Keyboard focus stays visible over hover and selection with
  `ring-ring`. Keep the inspected Model distinguishable from bulk selection.
- Never put a thick bar on one side of a card, row or icon. The background
  marks what is selected, and a dot with its word marks a state.
- Separate two regions once. A bordered tab bar needs no rule under it.
- Use `success`, `warning` and `destructive` for meaning. Always give the
  meaning in words. Check text, marks, focus and disabled states in both themes.
- Round every bordered box. Controls and Library cards use `rounded-md`
  (6px), panels and floating surfaces `rounded-lg` (8px). The floating
  primitive owns its corners. Keep dots, avatars, tracks and count pills round.
  Use `z-floating`, `z-nav`, `z-dropdown` and `z-overlay` for shared layers.
- Ordinary actions and unavailable controls keep the arrow. Use
  `cursor-action` and `cursor-disabled` on custom surfaces. Never override
  them with pointer, default, not-allowed or inline cursors. Reserve text,
  grab, grabbing and resize for those operations.

## Pages and navigation

Keep the desktop rail, global header and resizable workbench sidebar in the
shell. Preserve the sidebar’s width, open state and scroll position across
local changes. On narrow screens use the bottom navigation and More drawer.
Give every icon-only control an accessible name.

A document uses `PageContainer` for scrolling, full width, desktop padding and
bottom clearance. Use `width="prose"` for long reading. Library, search results,
split Model detail and public share own the available viewport. Keep a browsing
grid at work-area width with its filters and view controls beside the results.

Give each page one `h1` naming its subject. Start documents with `PageHeader`
and put page actions on the right. Put identifying metadata in its description.
Use a custom heading only when a full-viewport surface or specialized detail
layout owns the title. Give sections meaningful headings in reading order.

### Choose the level before the control

1. **Page tabs** switch peer views of the page. Put one `TabBar variant="framed"`
   below the page heading. Use its neutral fill, arrow keys, roving focus and
   clipped-edge cues. Pass layout classes only.
2. **Section switchers** replace one region inside that page. Put the control
   against that region’s heading or top rule. For peer panels use
   `TabBar variant="section"`: plain labels on the region’s top rule with an
   underline under the active one, never a second framed tab row. Costs
   sections and dashboard names use it. Pass `label` so each tab list has a
   distinct accessible name. Keep shared actions outside the changing body.
3. **Drill-down** opens one item or breakdown. Use a named row or link with
   a trailing chevron. Replace the local body, show Back with the parent name
   and focus the detail heading. Restore the originating row on return.
   Preserve filters, period, currency and list position. Keep addressable
   report state in the URL. Views someone moves between belong side by side in
   the section switcher, as Prints, Trends and Records do in Costs.
   A short inspection of one source record can use a Modal over that list.

A choice that changes the data in place is a filter. Use `RangeSegments` for a
short time window, a select for an indicator and a picker for a long list.
Keep the selected value visible. Give single-choice groups a label, checked
state and keyboard selection. Never use another tab row for a filter.

## Sections and records

One boundary groups one task. Keep the heading, controls, content and read
states together. Use a divider to separate related rows. Add a frame for an
independent task, table or editable group. Never wrap each row in a shadowed
`Card` or put a second card around an already framed panel.

- **Queue.** Keep filters and batch actions with the list. Use one `Card`
  when the toolbar and rows work together, as in Pending Imports. Add a
  description or icon only when it helps identify the task.
- **List and detail.** When comparing records, keep the selection visible
  beside its detail, as in Profiles and Shipments. Let a short list end at
  its last row. Put the selected name, state and actions together.
- **Data panel.** Use `StatsPanel` for a named region. Put scope, freshness or
  a local control in its header. Align content to the title’s 16px inset.
  A joined strip spans the body with one inset per figure and fine dividers.
  Use `SummaryStrip framed={false}` inside a panel.
- **Printer workbench.** Use `printer-desk-section` and `printer-desk-heading`
  in `src/components/printer-detail.css`. Keep the reading or job next to the
  relevant controls. Give sibling sections equal treatment. Keep live state
  visible while changing the time window.
  The Klipper layout gives each section a `data-panel` area, so sections in a
  row start and end on the same lines. Mark the one that takes the spare height
  with `printer-desk-fill`.
- **Inspector.** Use `InspectorSection` and `PropertyList` from
  `src/components/model-detail/inspector-section.tsx`. Align labels and values.
  Keep a missing editable property in place with the action that fills it.
  Give long descriptions the full row and a readable measure. Keep Favorite
  and Recommended distinct.

Keep enablement, safety state and actionable records visible. Reserve disclosure
for optional detail. Never use native `details` or `summary`. Let long names
wrap or truncate before counts or actions disappear. On narrow rows separate
the content and action bands. Keep actions reachable without horizontal scroll.
Confine a wide table’s scrolling to the table.

## Type and figures

Use Inter and sentence case for names, headings, labels, table headers, state
words and prose. Use `text-sm` or larger for decisions, instructions, errors
and reasons. Use `text-field` for compact controls. Reserve `text-xs` for
supporting detail such as timestamps, counts, unit suffixes, chart ticks,
compact headers and short Chip labels. It is the smallest size: 12px.

Use three weights: 400 for prose, 500 for labels, controls and state words, and
600 for titles, names and headline figures. Size and color carry the rest of
the hierarchy, so never reach for bold.

Use JetBrains Mono for figures that line up or change in place, identifiers and
technical keys. Words stay in Inter, also inside a mono reading: use
`MissingReading` for "not reported". Write labels in sentence case. Capitals are
for initials and for codes the user types, such as a currency.

### Lead with the answer

Use `src/components/statistics/figure.tsx`. Put the answer before the evidence.

- Give a headline a short `text-sm` label. Use `Figure` or `Reading` with
  proportional Inter semibold, `lg` (3xl) for the result and `md` (2xl) for
  its parts or peer figures in a strip. Keep the unit smaller and quieter.
  In a dispatch receipt, the shipment total outranks its two addends.
- Put change against a named comparison period on the next line. State coverage,
  denominator, source or time when it affects interpretation. Distinguish a
  recorded subtotal from a complete total and current availability from a
  historical quantity. Never imply a complete average from partial pricing.
- Follow with a trend, breakdown or supporting count. Use `TrendChart` with
  `height="fill"` for a calendar series that fills a panel, or a sparkline in
  a compact strip. A live metric names the series, latest value and time.
  Keep comparable readings aligned as they change.
- Use `RankingList` and `RankBand` for size relative to the leader. Put an
  unnamed group last in neutral. Use `MeasureBar` for a fraction of a known
  whole and print the counts or percentage alongside it. State the denominator.
  Neither length nor color can stand alone.

### Tables, money and units

Lead with the record name. Use real headers with row and column scope. Align
names to the start, numeric headings and values to the end. Use `tabular-nums`
and compact mono for columns of readings. Keep signs, number and unit together.
Use consistent precision within a measure. Label the sort and expose its state.

- Use `src/lib/currency.ts`. Pass decimal amounts to `formatMoney` and posted
  minor units to `formatMinorMoney` with their currency and supplied exponent.
  Preserve currency-specific precision, nonzero amounts below a minor unit and
  the extra digits of rates. Include the basis of a rate. Never total rounded
  display strings or combine currencies into one sum.
- `formatMoney` writes every amount with its currency's sign where the reader's
  language puts it, `$607.16` or `607,16 €`. In a single-currency table put the
  code once in a visible heading or caption that clearly covers the values and
  use `formatAmount` for the cells. Repeat the sign when that context is lost.
- Two costs, two names. **Filament cost** is the filament of completed prints
  and is the same figure on Home, Statistics and Costs for the same days.
  **Total cost** adds machine, power and extras. Never call either one "Cost"
  where both can be read.
  Use `Money` in `src/features/printers/cost-lots/presentation.tsx` for priced
  lot and ledger amounts. Its missing label means unpriced. Use
  `exactMoneyTitle` for supplementary precision only.
- Use `src/lib/format.ts` for numbers, durations and bytes. Format dates
  in the active locale and state the time zone when it affects the period. Use human storage units, hours and minutes in summaries
  and explicit input units. Keep conversions out of labels.
- Use `src/lib/electricity.ts` for readings, units and conversions everywhere.
  Show watts to one decimal and kWh to three, including trailing zeros and
  the formatter’s below-resolution indication. A total of 1 kWh or more in a
  report takes one decimal (`formatEnergyTotal`). Never append units in a screen
  or translation or convert mW or mWh locally.

### Missing readings and panel states

A measured zero is a value. A missing reading is a muted “—” **with a visible
reason**, or the reason alone when clearer. Supply `Figure.note`, a row message
or a clearly associated column note. “No accepted pieces” explains why a unit
cost cannot be computed. “Not priced” means something different. Use a shared
note only when it explains every affected value. Never rely on a tooltip,
color, a blank cell or “Unknown” alone. If the cause is unavailable, state what
was not recorded without guessing. Offer a permitted remedy when one exists.

Keep the smallest independently useful region mounted through these states.
Use `PanelStatus` for supported dashboard reads and the same distinctions
elsewhere.

| State | Show |
| --- | --- |
| First read | Stable heading and controls with a matching `Skeleton` or a compact status for a short wait. Reserve the body. Wait for dependent fields before revealing a form. |
| Refresh | Keep valid same-scope content visible and mark it busy. Never carry old facts across identity, scope or permission changes. |
| Successful, empty | Name what is absent and the relevant period, date basis or filter. Use `EmptyState` for a page, card or list: its icon, one sentence, what the place is for and the button that starts it. A page whose header already holds that button may leave it out. A filter that matches nothing offers to clear it. A small region inside a panel takes one inline sentence. |
| Partial | Show known facts with coverage and reasons for gaps. Isolate a failed supporting read and its recovery. |
| Unavailable or denied | Name the missing setup or access. Hide restricted data and offer only actions the operator can take. |
| Failed read | Use `ErrorState` with a useful message and local Retry when retryable. Keep unrelated work available. Never show an empty result or duplicate the error in a toast. |

### Charts

Change the shared owners for Statistics, cost reports and printer telemetry.

- `src/lib/chart-style.ts` owns `CHART_GRID`, `CHART_TICK`, `valueAxis`,
  strokes, cursors, references, `activeDot`, column caps, widths and gaps.
  Use round ticks from zero, a fitted gutter and a unit on the top tick.
  Keep baseline corners square. Label peak and latest columns only.
- `src/components/ui/chart.tsx` owns `ChartFill` for one series,
  `ChartColumnFill` for columns, `ChartHatch` for a running bucket,
  `SeriesKey`, `ChartLegend`, `ChartTooltipCard` and `ChartTooltipRow`. Keep overlapping series as lines. Give each a named key,
  latest reading and tooltip row. Identify totals so far. A missing period
  breaks the line. Never bridge it or substitute zero.
- `src/components/statistics/plot.tsx` owns the axes, cursor, keyboard reading
  and range motion of `TrendChart`, `BarsChart` and `OutcomesChart`. Give it
  every bucket of the range, recorded or not. Keep a chart mounted across
  ranges with `Held`, keyed by what it is about.
- Use the theme’s chart palette and neutral slot. Check 3:1 against the card
  and distinguish series under color-vision loss in both themes. Make values
  available beyond hover. Use `RevealMore` for long dashboards.

## Actions and state

Use `Button` and `buttonVariants`. Set size through `size` only. Choose at
most one filled primary per task. As the next step changes, keep the controls
in place and change emphasis. A disabled primary stays a grey button, and the
words beside it say what is missing.

- Use `default` for the next command, `outline` for secondary commands,
  Refresh, Retry and Cancel, and `ghost` for quiet actions such as Back.
  A blocking `ReadFailure` can make Retry the sole primary.
- Keep at most two visible secondary actions per object. Move the rest to a
  named `DropdownMenu`. Put destructive actions last after a separator.
  Use `danger` before confirmation and filled `destructive` only to confirm.
  The printer's Emergency stop is the one exception: filled, on every tab.
- Use sentence-case verbs. Give success feedback a useful next action when
  there is one.
- Keep an icon only where it is scanned faster than its label: navigation,
  toolbars, state and icon-only controls. Titles and most buttons carry none.
  Draw it at 12, 16 or 20px. `globals.css` gives every Lucide icon the same
  line at each size, so never pass `strokeWidth`. Larger drawings only stand in
  for a missing picture or head an `EmptyState`.
- Give each meaning one icon. A down chevron opens choices, a trailing right
  chevron opens something inside PrintStash, `ArrowUpRight` leaves the app,
  `RefreshCw` reads again and `Power` restarts a machine.
- Use a neutral `Badge` for a count or kind. Use `Chip` for state on a row or
  card, with a colored dot or icon and readable words. Use a dot and plain
  text in a section heading. `PrinterStatusBadge` gives each printer state one
  color: green ready, blue printing, amber paused, amber text offline and red
  text error, so the two that need someone stand out. A numerical change uses `ChangeChip`.

## Forms and overlays

- Every way into a print is one dialog of one size, `printDialogSize`: what to
  print at the left, where it goes at the right. `PrintDialogFooter` says what the
  command will do or what it still needs. Propose a printer that is ready.
- Use `FormField`, `Input`, `PasswordToggle`, `FieldErrors` and
  `useFormValidation`. Mark optional fields. Use `noValidate`, identify the
  invalid control and associate the error beneath it. Preserve drafts on
  failure. Show pending submission and prevent duplicate commands.
- A label over its control is `text-field`, medium, 6px above it. `FormField` does
  that. Give a label that wraps its control by hand the `field-label` class.
- Show a page's save bar only while something is unsaved.
- Use `Switch` for an on/off setting, `Checkbox` for independent options
  and `RadioOption` for visible single choices. Use `Segmented` to switch
  between two to five short, exclusive views of the same list, with the count
  beside the name when it helps. Make the label clickable.
  Keep On/Off readable and check keyboard behavior.
- Use native `select` for a plain list. Keep the shared customizable select
  and native fallback. Use `OptionPicker` for searchable, growing choices. Give
  an option its state as a `badge`, so the chosen one shows it too.
  Use `dropdown-field` on custom triggers and `useComboboxNav` for listbox
  navigation. Open below when possible, above when needed.
- Use `DropdownMenu` for actions and rich rows. Support arrow keys, outside
  dismissal and Escape back to the trigger. Use `ModalShell`, `Modal` or
  `Drawer` for modal work. Trap focus, lock scroll and restore focus on close.
  Never build a private overlay or call browser dialogs.
- Use `ConfirmModal` for approval. State the consequence, focus Cancel first
  and name the action. Keep the dialog open while busy. Confirm removal,
  loss of work or a safety override with `destructive`. Use `default` for
  ordinary approval. Use the confirmation layout of `Modal` for multiple
  outcomes.

## Settings

Compose `src/components/settings-card.tsx` and `settings-controls.ts`.
Use `SettingsNav` once, in the sidebar or the page rail, and `SettingsToc`
for three or more groups on wide screens. Keep the compact tab navigation
on phones. Preserve the selected section when restoring the sidebar.

Put `SettingsGroupHead` above the group box. In `SettingsCard` keep label
and help together opposite the control. Use `SettingsSwitch`,
`SettingsSegmented` for short choices and `SettingsChoiceCards` for choices
with detail. Dim and disable dependent controls when their parent is off.
Use one visible outline action per row and `SettingsRowMenu` for the rest.
Keep irreversible actions in the danger group.

Use `SettingsStatus` for a dot and state word, `SettingsScope` for the neutral
browser or Vault scope, `SettingsNotice` for a consequence and
`SettingsEmptyRow` for an empty list. Keep safety warnings and recovery actions
visible above routine configuration.

Order a section by what people come to do. Put its state and main action first in
`SettingsBanner`, then the lists, then routine and advanced options. A page that
saves several fields together uses one `SettingsSaveBar`, shown only while
something differs. A card that is a form of its own, such as a connection, ends in
`settings-card-foot`: one button named **Save** at the right, checks such as Test
before it and Remove at the far left. A control that saves itself has no button and
confirms with the toast "Saved.". Dialogs and lists that write one thing at once
have no save bar.

Show lists of people, keys, backups and destinations as `settings-table` with a
labelled header row. Below 48rem each row stacks. Choose access where it is shown,
with `AccessMenu`, which explains each level and writes the choice immediately.
Show a sequence that a person follows, such as connecting the browser extension,
as numbered `settings-step` items and mark the finished ones.

## Motion

Route navigation never animates. Keep the shell stationary. Never add a
page transition, bounce, cascade or text crossfade. Typing, refreshes,
selection counts and dialog-only URL changes never replay an entrance.

- Use named timings only. `duration-press` (150ms) for press and hover,
  `duration-fast` (200ms) for modal motion and `duration-slow` (300ms) for
  drawers. Use `ease-out` for entrances and exits, `ease-in-out` for movement
  on screen and `ease-settle` for shared depth. Nothing over 300ms.
- Animate movement with transform and opacity. List properties explicitly
  for color and border changes. Scale progress fills from the start edge.
  Never animate layout per frame in a feature. Keep the existing sidebar
  resize and clipped collection reveal isolated in their shared owners.
- Keep press feedback local. Floating menus enter from the trigger and modals
  from the center, using the shared depth token. Never scale from zero.
  Keep exits mounted with `useMountTransition` and match `DURATION` in
  `src/lib/overlay.ts` to the actual CSS timing. Retarget from visible position,
  velocity or opacity. Keep input responsive.
- Use `useContentReveal` for local section handoffs at natural size. Keep its
  library timing in the hook. Never layer an entrance class on the same
  content. Use `useEntranceWindow` for virtualized entrances. Preserve decoded
  previews and placeholder geometry. Never replay a reveal on scroll or reflow.
- Use `useChartEntrance` when a chart first appears: a line follows its days,
  a column rises from the baseline, a bar grows from its start edge and a ring
  closes. It plays once. A new range moves the marks instead of replaying it.
- Keep the nonmodal Library inspector docked on the right. Let
  `useInspectorMotion` own its entire trip. Swap Models in place, make closed
  content inert immediately and return focus to the opener.
- Respect reduced motion in CSS at matching specificity and in script.
  Settle spatial movement immediately. Preserve visible focus, state and
  feedback. Gate hover motion on hover support.

## Before shipping

Check the real desktop flow at 1920×1080 with the main sidebar collapsed in
light and dark. Follow the next action by pointer and keyboard, including
Back, dismissal, focus return and reduced motion. Check long labels, zero,
partial data, empty, pending, denied and failed reads. Verify a saved change
after reload when the workflow writes.

Keep all five counts at zero. No `transition-all`, no `ease-in`, no raw
durations or cubic-beziers, no arbitrary `[var(--…)]` colors and no native
`prompt`, `alert` or `confirm` calls, including their `window` forms.
Keep the design, cursor, native-dialog, chart and electricity guards intact.
