import { useId, useRef, useState, type DragEvent, type ReactNode } from "react";
import { Check, ChevronDown, GripVertical, MoreHorizontal, Pencil } from "lucide-react";

import { DashboardPanelBody } from "@/components/statistics/dashboard-panel-body";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import type { DashboardPanel, PanelWidth } from "@/lib/api/dashboards";
import {
  groupingLabel,
  groupingOf,
  groupingsFor,
  panelTitle,
  printerOf,
  subjectLabel,
  subjectOf,
  SUBJECTS,
  withGrouping,
  withPrinter,
  withSubject,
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
}: {
  label: string;
  value: T;
  options: readonly { value: T; label: string }[];
  onChange: (value: T) => void;
  strong?: boolean;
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
      contentClassName="flex max-h-80 w-56 flex-col overflow-y-auto border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          ref={opener}
          data-menu-trigger
          type="button"
          variant={strong ? "outline" : "ghost"}
          size="xs"
          className={cn(
            "h-7 gap-1 px-2",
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
      {options.map((option) => (
        <MenuRow
          key={String(option.value)}
          label={option.label}
          checked={option.value === value}
          onSelect={() => {
            setOpen(false);
            opener.current?.focus();
            onChange(option.value);
          }}
        />
      ))}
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
            "h-6 rounded px-2 text-xs font-medium text-muted-foreground",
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
  onMove,
  onRemove,
}: {
  panel: DashboardPanel;
  title: string;
  first: boolean;
  last: boolean;
  onResize: (width: PanelWidth) => void;
  onMove: (offset: -1 | 1) => void;
  onRemove: () => void;
}) {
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
          className="size-7"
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

/** The header as a sentence of choices: what, by what, on which printers, drawn how. */
function EditingHeader({
  panel,
  printers,
  onChange,
}: {
  panel: DashboardPanel;
  printers: readonly PrinterChoice[];
  onChange: (panel: DashboardPanel) => void;
}) {
  const subject = subjectOf(panel);
  const grouping = groupingOf(panel);
  const printer = printerOf(panel);
  const printerOptions = [
    { value: null, label: uiText("dashboards.allPrinters") },
    ...printers.map((choice) => ({ value: choice.id, label: choice.name })),
  ];
  if (printer !== undefined && printer !== null && !printers.some((p) => p.id === printer))
    printerOptions.push({ value: printer, label: uiText("dashboards.unknownPrinter") });
  return (
    <>
      <HeaderPicker
        strong
        label={uiText("dashboards.show")}
        value={subject}
        options={SUBJECTS.map((value) => ({ value, label: subjectLabel(value) }))}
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
        <span className="text-sm text-muted-foreground">
          {uiText(subject === "materials" ? "dashboards.byMaterial" : "dashboards.byCause")}
        </span>
      )}
      {printer !== undefined && (
        <>
          <span className="text-sm text-muted-foreground">{uiText("dashboards.on")}</span>
          <HeaderPicker
            label={uiText("Printer")}
            value={printer}
            options={printerOptions}
            onChange={(value) => onChange(withPrinter(panel, value))}
          />
        </>
      )}
      {panel.kind === "trend" && (
        <div className="ml-auto">
          <ChartToggle value={panel.chart} onChange={(chart) => onChange({ ...panel, chart })} />
        </div>
      )}
    </>
  );
}

/**
 * One panel on a dashboard. Its header names what it shows; editing turns the
 * header into the choices themselves, so a panel changes where it is read.
 */
export function DashboardPanelCard({
  panel,
  windows,
  currency,
  printers,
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
  printers: readonly PrinterChoice[];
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
  const printer = printerOf(panel);
  return (
    <Card
      role="region"
      aria-labelledby={titleId}
      className={cn(
        "flex min-w-0 flex-col overflow-hidden",
        editing && "border-primary ring-2 ring-ring/20",
        dragging && "opacity-50",
      )}
    >
      <div className="flex min-h-10 flex-wrap items-center gap-x-2 gap-y-1 border-b bg-muted/30 py-1.5 pr-2 pl-4">
        <h2
          id={titleId}
          className={editing ? "sr-only" : "min-w-0 flex-1 truncate text-sm font-semibold"}
        >
          {title}
        </h2>
        {editing ? (
          <EditingHeader panel={panel} printers={printers} onChange={onChange} />
        ) : (
          printer !== undefined && (
            <span className="text-xs text-muted-foreground">{printerName(printers, printer)}</span>
          )
        )}
        <div className={cn("flex items-center gap-0.5", !editing && "ml-1")}>
          {editing ? (
            <Button type="button" size="xs" className="h-7" onClick={onDone}>
              {uiText("Done")}
            </Button>
          ) : (
            <>
              <button
                type="button"
                draggable
                onDragStart={onDragStart}
                onDragEnd={onDragEnd}
                aria-label={uiText("dashboards.dragPanel", { title })}
                title={uiText("dashboards.dragHint")}
                className="flex size-7 cursor-grab items-center justify-center rounded-md text-muted-foreground hover:bg-muted active:cursor-grabbing"
              >
                <GripVertical aria-hidden className="size-4" />
              </button>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="size-7"
                aria-label={uiText("dashboards.editPanel", { title })}
                onClick={onEdit}
              >
                <Pencil aria-hidden className="size-3.5" />
              </Button>
            </>
          )}
          <PanelMenu
            panel={panel}
            title={title}
            first={first}
            last={last}
            onResize={(width) => onChange({ ...panel, width })}
            onMove={onMove}
            onRemove={onRemove}
          />
        </div>
      </div>
      <div className="px-4 py-3">
        <DashboardPanelBody panel={panel} windows={windows} currency={currency} />
      </div>
    </Card>
  );
}
