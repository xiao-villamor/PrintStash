import { useId, useRef, useState, type DragEvent, type ReactNode } from "react";
import { Check, ChevronDown, GripVertical, MoreHorizontal, Pencil, RefreshCw } from "lucide-react";

import { CostDashboardEditor } from "@/components/statistics/cost-dashboard-panel";
import { DashboardPanelBody } from "@/components/statistics/dashboard-panel-body";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import type { AnalyticsPanel, DashboardPanel, ListOrder, PanelWidth } from "@/lib/api/dashboards";
import { CATALOG_METRICS, CATALOG_SPECS } from "@/lib/catalog-panels";
import {
  costDashboardText,
  groupingLabel,
  groupingOf,
  groupingsFor,
  orderOf,
  panelTitle,
  printerOf,
  PRINT_SUBJECTS,
  scopesOf,
  subjectLabel,
  subjectOf,
  TOPIC_LABELS,
  withCollection,
  withGrouping,
  withMaterial,
  withOrder,
  withPrinter,
  withSubject,
  type PanelSubject,
} from "@/lib/dashboard-panels";
import { uiText } from "@/lib/locale";
import type { OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

// The shared menu row style used by every card and row menu.
import "../library-items.css";

export interface PrinterChoice {
  id: number;
  name: string;
}

/** What a panel's header can narrow it to, and who is choosing. */
export interface ScopeChoices {
  printers: readonly PrinterChoice[];
  collections: readonly { id: number; name: string }[];
  materials: readonly string[];
  /** Administrators also see the fleet metrics only they may read. */
  admin: boolean;
  /** The lists that could not be read, each with a way to read it again. */
  failures: ScopeFailures;
}

export type ScopeFailures = Partial<Record<"printers" | "collections" | "materials", () => void>>;

const ORDERS = [
  [{ sort_by: "value", direction: "desc" }, "dashboards.largestFirst"],
  [{ sort_by: "value", direction: "asc" }, "dashboards.smallestFirst"],
  [{ sort_by: "name", direction: "asc" }, "dashboards.nameAscending"],
  [{ sort_by: "name", direction: "desc" }, "dashboards.nameDescending"],
] as const satisfies readonly (readonly [ListOrder, string])[];

const WIDTHS = [
  [1, "dashboards.narrow"],
  [2, "dashboards.wide"],
  [3, "dashboards.fullWidth"],
] as const satisfies readonly (readonly [PanelWidth, string])[];

function MenuRow({
  label,
  onSelect,
  checked,
  disabled,
  destructive = false,
}: {
  label: ReactNode;
  onSelect: () => void;
  checked?: boolean;
  disabled?: boolean;
  destructive?: boolean;
}) {
  const checkable = checked !== undefined;
  return (
    <button
      type="button"
      role={checkable ? "menuitemradio" : "menuitem"}
      aria-checked={checkable ? checked : undefined}
      disabled={disabled}
      className={cn("library-card-menu-item", destructive && "text-destructive")}
      onClick={onSelect}
    >
      {checkable && <Check aria-hidden className={checked ? "size-4" : "size-4 opacity-0"} />}
      {label}
    </button>
  );
}

/** One choice in a panel's header sentence, as a button that opens its options. */
function HeaderPicker<T extends string | number | null>({
  label,
  value,
  options,
  onChange,
  strong = false,
  onRetry,
}: {
  label: string;
  value: T;
  /** Options in order; a `group` heads the run of options that share it. */
  options: readonly { value: T; label: string; group?: string }[];
  onChange: (value: T) => void;
  strong?: boolean;
  /** Set when the options could not be read: the menu says so and offers Retry. */
  onRetry?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const current = options.find((option) => option.value === value)?.label ?? "";
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      portal
      returnFocusRef={opener}
      aria-label={label}
      className="min-w-0 max-w-full @max-[30rem]/panel:flex @max-[30rem]/panel:flex-[1_1_9rem] @max-[30rem]/panel:self-stretch"
      contentClassName="flex max-h-80 w-56 flex-col overflow-y-auto border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          ref={opener}
          data-menu-trigger
          type="button"
          variant={strong ? "outline" : "ghost"}
          size="xs"
          className={cn(
            "h-auto min-h-7 max-w-full gap-1 px-2 whitespace-normal wrap-anywhere pointer-coarse:min-h-11 @max-[30rem]/panel:w-full @max-[30rem]/panel:justify-between @max-[30rem]/panel:text-start",
            strong ? "text-sm font-semibold" : "bg-muted text-foreground hover:bg-border",
          )}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={`${label}: ${current}`}
          onClick={() => setOpen((shown) => !shown)}
        >
          {current}
          <ChevronDown aria-hidden className="size-3.5 text-muted-foreground" />
        </Button>
      }
    >
      {options.map((option, index) => [
        option.group !== undefined && option.group !== options[index - 1]?.group && (
          <div
            key={`group-${option.group}`}
            role="presentation"
            className="px-3 pt-2 pb-1 text-xs font-semibold text-muted-foreground"
          >
            {option.group}
          </div>
        ),
        <MenuRow
          key={String(option.value)}
          label={option.label}
          checked={option.value === value}
          onSelect={() => {
            setOpen(false);
            opener.current?.focus();
            onChange(option.value);
          }}
        />,
      ])}
      {onRetry && (
        <MenuRow
          key="retry"
          label={
            <span className="flex items-center gap-2 text-destructive">
              <RefreshCw aria-hidden className="size-4" />
              {uiText("Couldn't load this list. Retry")}
            </span>
          }
          onSelect={onRetry}
        />
      )}
    </DropdownMenu>
  );
}

function ChartToggle({
  value,
  onChange,
}: {
  value: "line" | "bars";
  onChange: (value: "line" | "bars") => void;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={uiText("dashboards.chartType")}
      className="flex gap-0.5 rounded-md border bg-card p-0.5"
    >
      {(["line", "bars"] as const).map((chart) => (
        <button
          key={chart}
          type="button"
          role="radio"
          aria-checked={value === chart}
          onClick={() => onChange(chart)}
          className={cn(
            "h-6 rounded px-2 text-xs font-medium text-muted-foreground pointer-coarse:h-11",
            value === chart && "bg-accent text-foreground",
          )}
        >
          {uiText(chart === "line" ? "dashboards.line" : "dashboards.bars")}
        </button>
      ))}
    </div>
  );
}

function PanelMenu({
  panel,
  title,
  first,
  last,
  onResize,
  onOrder,
  onMove,
  onRemove,
}: {
  panel: DashboardPanel;
  title: string;
  first: boolean;
  last: boolean;
  onResize: (width: PanelWidth) => void;
  onOrder: (order: ListOrder) => void;
  onMove: (offset: -1 | 1) => void;
  onRemove: () => void;
}) {
  const order = orderOf(panel);
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const choose = (run: () => void) => () => {
    setOpen(false);
    opener.current?.focus();
    run();
  };
  const label = uiText("dashboards.actionsFor", { title });
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      portal
      align="end"
      returnFocusRef={opener}
      aria-label={label}
      contentClassName="flex w-52 flex-col border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          ref={opener}
          data-menu-trigger
          type="button"
          variant="ghost"
          size="icon-sm"
          className="size-7 pointer-coarse:size-11"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={label}
          onClick={() => setOpen((shown) => !shown)}
        >
          <MoreHorizontal aria-hidden className="size-4" />
        </Button>
      }
    >
      {WIDTHS.map(([width, key]) => (
        <MenuRow
          key={width}
          label={uiText(key)}
          checked={panel.width === width}
          onSelect={choose(() => onResize(width))}
        />
      ))}
      {order && (
        <>
          <div role="separator" className="my-1 border-t" />
          <div
            role="presentation"
            className="px-3 pt-1 pb-1 text-xs font-semibold text-muted-foreground"
          >
            {uiText("dashboards.sort")}
          </div>
          {ORDERS.map(([option, key]) => (
            <MenuRow
              key={key}
              label={uiText(key)}
              checked={order.sort_by === option.sort_by && order.direction === option.direction}
              onSelect={choose(() => onOrder(option))}
            />
          ))}
        </>
      )}
      <div role="separator" className="my-1 border-t" />
      <MenuRow
        label={uiText("dashboards.moveEarlier")}
        disabled={first}
        onSelect={choose(() => onMove(-1))}
      />
      <MenuRow
        label={uiText("dashboards.moveLater")}
        disabled={last}
        onSelect={choose(() => onMove(1))}
      />
      <div role="separator" className="my-1 border-t" />
      <MenuRow label={uiText("dashboards.removePanel")} destructive onSelect={choose(onRemove)} />
    </DropdownMenu>
  );
}

function printerName(printers: readonly PrinterChoice[], id: number | null) {
  if (id === null) return uiText("dashboards.allPrinters");
  return printers.find((printer) => printer.id === id)?.name ?? uiText("dashboards.unknownPrinter");
}

interface SubjectOption {
  value: PanelSubject;
  label: string;
  group: string;
}

function subjectOptions(admin: boolean): SubjectOption[] {
  const prints = uiText("dashboards.prints");
  return [
    ...PRINT_SUBJECTS.map((value) => ({ value, label: subjectLabel(value), group: prints })),
    ...CATALOG_METRICS.filter((metric) => admin || !CATALOG_SPECS[metric].admin).map((metric) => ({
      value: metric,
      label: subjectLabel(metric),
      group: uiText(TOPIC_LABELS[CATALOG_SPECS[metric].topic]),
    })),
  ];
}

/** Keep a stored choice listed even when it has gone from the choices. */
function withStored<T>(options: { value: T; label: string }[], stored: T | null, missing: string) {
  if (stored !== null && !options.some((option) => option.value === stored))
    options.push({ value: stored, label: missing });
  return options;
}

/** The header as a sentence of choices: what, by what, on which printers, drawn how. */
function EditingHeader({
  panel,
  choices,
  onChange,
}: {
  panel: AnalyticsPanel;
  choices: ScopeChoices;
  onChange: (panel: DashboardPanel) => void;
}) {
  const subject = subjectOf(panel);
  const grouping = groupingOf(panel);
  const printer = printerOf(panel);
  const scopes = scopesOf(panel);
  return (
    <>
      <HeaderPicker
        strong
        label={uiText("dashboards.show")}
        value={subject}
        options={subjectOptions(choices.admin)}
        onChange={(value) => onChange(withSubject(panel, value))}
      />
      {grouping !== null ? (
        <HeaderPicker
          label={uiText("dashboards.groupBy")}
          value={grouping}
          options={groupingsFor(subject).map((value) => ({ value, label: groupingLabel(value) }))}
          onChange={(value) => onChange(withGrouping(panel, value))}
        />
      ) : (
        (subject === "materials" || subject === "failure_causes") && (
          <span className="text-sm text-muted-foreground">
            {uiText(subject === "materials" ? "dashboards.byMaterial" : "dashboards.byCause")}
          </span>
        )
      )}
      {printer !== undefined && (
        <>
          <span className="text-sm text-muted-foreground @max-[30rem]/panel:hidden">
            {uiText("dashboards.on")}
          </span>
          <HeaderPicker
            label={uiText("Printer")}
            value={printer}
            options={withStored<number | null>(
              [
                { value: null, label: uiText("dashboards.allPrinters") },
                ...choices.printers.map((choice) => ({ value: choice.id, label: choice.name })),
              ],
              printer,
              uiText("dashboards.unknownPrinter"),
            )}
            onChange={(value) => onChange(withPrinter(panel, value))}
            onRetry={choices.failures.printers}
          />
        </>
      )}
      {scopes.includes("collection") && (
        <>
          <span className="text-sm text-muted-foreground @max-[30rem]/panel:hidden">
            {uiText("dashboards.in")}
          </span>
          <HeaderPicker
            label={uiText("dashboards.collection")}
            value={panel.collection_id}
            options={withStored<number | null>(
              [
                { value: null, label: uiText("dashboards.allCollections") },
                ...choices.collections.map((choice) => ({ value: choice.id, label: choice.name })),
              ],
              panel.collection_id,
              uiText("dashboards.unknownCollection"),
            )}
            onChange={(value) => onChange(withCollection(panel, value))}
            onRetry={choices.failures.collections}
          />
        </>
      )}
      {scopes.includes("material") && (
        <HeaderPicker
          label={uiText("dashboards.material")}
          value={panel.material_type}
          options={withStored<string | null>(
            [
              { value: null, label: uiText("dashboards.allMaterials") },
              ...choices.materials.map((material) => ({ value: material, label: material })),
            ],
            panel.material_type,
            panel.material_type ?? "",
          )}
          onChange={(value) => onChange(withMaterial(panel, value))}
          onRetry={choices.failures.materials}
        />
      )}
      {panel.kind === "trend" && (
        <div className="ml-auto">
          <ChartToggle value={panel.chart} onChange={(chart) => onChange({ ...panel, chart })} />
        </div>
      )}
    </>
  );
}

/** What the panel is narrowed to, for the header while it is not being edited. */
function scopeSummary(panel: DashboardPanel, choices: ScopeChoices) {
  if (panel.kind === "cost_report")
    return costDashboardText("costDashboards.range", {
      days: panel.days,
      currency: panel.currency,
    });
  // A panel over every printer says nothing; only a narrowed one names its scope.
  const printer = printerOf(panel);
  const parts = [
    printer === undefined || printer === null ? null : printerName(choices.printers, printer),
    panel.collection_id === null
      ? null
      : (choices.collections.find((choice) => choice.id === panel.collection_id)?.name ??
        uiText("dashboards.unknownCollection")),
    panel.material_type,
  ];
  return parts.filter(Boolean).join(" · ");
}

/**
 * One panel on a dashboard. Its header names what it shows; editing turns the
 * header into the choices themselves, so a panel changes where it is read.
 */
export function DashboardPanelCard({
  panel,
  windows,
  currency,
  choices,
  editing,
  first,
  last,
  dragging,
  onEdit,
  onDone,
  onChange,
  onMove,
  onRemove,
  onDragStart,
  onDragEnd,
}: {
  panel: DashboardPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  choices: ScopeChoices;
  editing: boolean;
  first: boolean;
  last: boolean;
  dragging: boolean;
  onEdit: () => void;
  onDone: () => void;
  onChange: (panel: DashboardPanel) => void;
  onMove: (offset: -1 | 1) => void;
  onRemove: () => void;
  onDragStart: (event: DragEvent<HTMLElement>) => void;
  onDragEnd: () => void;
}) {
  const titleId = useId();
  const title = panelTitle(panel);
  const summary = scopeSummary(panel, choices);
  const costPanel = panel.kind === "cost_report";
  const canEdit = !costPanel || choices.admin;
  const isEditing = editing && canEdit;
  return (
    <Card
      role="region"
      aria-labelledby={titleId}
      className={cn(
        "@container/panel group/panel flex h-full min-w-0 flex-col overflow-hidden",
        isEditing && "border-primary ring-2 ring-ring/20",
        dragging && "opacity-50",
      )}
    >
      <div className="flex min-h-10 flex-wrap items-center gap-x-2 gap-y-1 border-b bg-muted/30 py-1.5 pr-2 pl-4 pointer-coarse:py-1">
        <h2
          id={titleId}
          className={
            isEditing && !costPanel
              ? "sr-only"
              : "min-w-0 flex-[1_1_9rem] wrap-anywhere text-sm font-semibold @min-[30rem]/panel:truncate"
          }
        >
          {title}
        </h2>
        {isEditing && !costPanel ? (
          <EditingHeader panel={panel} choices={choices} onChange={onChange} />
        ) : (
          summary && (
            <span className="min-w-0 wrap-anywhere text-xs text-muted-foreground @max-[26rem]/panel:order-last @max-[26rem]/panel:w-full">
              {summary}
            </span>
          )
        )}
        <div
          className={cn(
            "flex items-center gap-0.5",
            isEditing && !costPanel && "@max-[30rem]/panel:w-full @max-[30rem]/panel:justify-end",
            // The tools wait out of sight until the panel is pointed at or focused.
            !isEditing &&
              "ml-1 opacity-0 transition-opacity duration-press group-hover/panel:opacity-100 group-focus-within/panel:opacity-100 has-[[aria-expanded=true]]:opacity-100 pointer-coarse:opacity-100",
          )}
        >
          {isEditing ? (
            <Button
              type="button"
              size="xs"
              variant={costPanel ? "outline" : "default"}
              className="h-7 pointer-coarse:h-11"
              onClick={onDone}
            >
              {uiText(costPanel ? "Cancel" : "Done")}
            </Button>
          ) : (
            <>
              {/* On touch screens the menu moves panels without competing with vertical scrolling. */}
              <button
                type="button"
                draggable
                onDragStart={onDragStart}
                onDragEnd={onDragEnd}
                aria-label={uiText("dashboards.dragPanel", { title })}
                title={uiText("dashboards.dragHint")}
                className="flex size-7 cursor-grab items-center justify-center rounded-md text-muted-foreground hover:bg-muted active:cursor-grabbing pointer-coarse:hidden"
              >
                <GripVertical aria-hidden className="size-4" />
              </button>
              {canEdit && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className="size-7 pointer-coarse:size-11"
                  aria-label={uiText("dashboards.editPanel", { title })}
                  onClick={onEdit}
                >
                  <Pencil aria-hidden className="size-3.5" />
                </Button>
              )}
            </>
          )}
          <PanelMenu
            panel={panel}
            title={title}
            first={first}
            last={last}
            onResize={(width) => onChange({ ...panel, width })}
            onOrder={(next) => onChange(withOrder(panel, next))}
            onMove={onMove}
            onRemove={onRemove}
          />
        </div>
      </div>
      <div
        className={cn(
          "flex flex-1 flex-col",
          // The summary strip runs to the panel's edges; its figures carry the padding.
          panel.kind === "summary" && !isEditing ? "p-0" : "p-4",
        )}
      >
        {isEditing && costPanel ? (
          <CostDashboardEditor
            panel={panel}
            onSave={(next) => {
              onChange(next);
              onDone();
            }}
          />
        ) : (
          <DashboardPanelBody panel={panel} windows={windows} currency={currency} />
        )}
      </div>
    </Card>
  );
}
