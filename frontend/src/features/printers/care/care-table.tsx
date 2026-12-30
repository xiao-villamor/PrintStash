import { Button } from "@/components/ui/button";
import { SettingsRowMenu } from "@/components/settings-card";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { CareInterval, FleetCare, PrinterRead } from "@/types";

import {
  careLabel,
  careNeed,
  careStatuses,
  hoursLeftText,
  shortDate,
  type CareStatus,
} from "./care";
import { routingHoldText, type RoutingAction } from "./routing";
import { useCareText, type CareText } from "./text";

const SOON_SHARE = 0.88;

function barTone(share: number): string {
  if (share >= 1) return "bg-warning";
  return share >= SOON_SHARE ? "bg-foreground/80" : "bg-muted-foreground/60";
}

function everyText(text: CareText, interval: number): string {
  return text("every", { hours: formatNumber(interval) });
}

function CareCell({ status: { care, interval, progress } }: { status: CareStatus }) {
  const text = useCareText();
  const overdue = progress !== null && progress.share >= 1;
  return (
    <div className="min-w-0" data-care={care}>
      <p className="mb-1 text-xs text-muted-foreground @4xl/care:sr-only">
        {careLabel(text, care)} · {everyText(text, interval)}
      </p>
      <p className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm tabular-nums">
        {progress ? (
          <>
            <span className={`font-semibold ${overdue ? "text-warning" : ""}`}>
              {hoursLeftText(text, progress.hoursLeft)}
            </span>
            <span className="text-xs text-muted-foreground">
              {text("last", { date: shortDate(progress.lastDoneAt) })}
            </span>
          </>
        ) : (
          <span className="text-muted-foreground">{text("noRecord")}</span>
        )}
      </p>
      <span aria-hidden className="mt-2 block h-1.5 overflow-hidden rounded-full bg-muted">
        {progress && (
          <span
            className={`block h-full rounded-full ${barTone(progress.share)}`}
            style={{ width: `${Math.min(100, Math.round(progress.share * 100))}%` }}
          />
        )}
      </span>
    </div>
  );
}

function PrinterSummary({ printer, printHours }: { printer: PrinterRead; printHours: number }) {
  const text = useCareText();
  const hold = routingHoldText(printer);
  return (
    <div className="min-w-0">
      <h3 className="text-field font-semibold wrap-anywhere">{printer.name}</h3>
      <p className="text-xs text-muted-foreground tabular-nums">
        {text("printHours", { hours: formatNumber(Math.round(printHours)) })}
        {printer.is_default && ` · ${uiText("Default printer")}`}
      </p>
      {hold !== null && <p className="text-xs text-muted-foreground wrap-anywhere">{hold}</p>}
    </div>
  );
}

export interface PrinterActions {
  onLog: (printer: PrinterRead, statuses: readonly CareStatus[]) => void;
  onPlan: (printer: PrinterRead) => void;
  routing: (printer: PrinterRead) => RoutingAction[];
  busy: boolean;
}

function PrinterRow({
  printer,
  statuses,
  printHours,
  actions,
}: {
  printer: PrinterRead;
  statuses: readonly CareStatus[];
  printHours: number;
  actions: PrinterActions;
}) {
  const text = useCareText();
  return (
    <li className="relative grid gap-y-4 border-t border-border px-5 py-4 @4xl/care:col-span-full @4xl/care:grid-cols-subgrid @4xl/care:items-center">
      <div className="pr-28 @4xl/care:pr-0">
        <PrinterSummary printer={printer} printHours={printHours} />
      </div>
      {statuses.map((status) => (
        <CareCell key={status.care} status={status} />
      ))}
      <div className="absolute top-3 right-3 flex items-center gap-1 @4xl/care:static @4xl/care:justify-end">
        <Button
          size="sm"
          variant="outline"
          aria-label={text("logOn", { printer: printer.name })}
          onClick={() => actions.onLog(printer, statuses)}
        >
          {text("log")}
        </Button>
        <SettingsRowMenu
          label={uiText("More actions for {value1}", { value1: printer.name })}
          disabled={actions.busy}
          items={[
            { label: text("plan"), onSelect: () => actions.onPlan(printer) },
            ...actions.routing(printer),
          ]}
        />
      </div>
    </li>
  );
}

function CareHeader({
  intervals,
  onEditIntervals,
}: {
  intervals: readonly CareInterval[];
  onEditIntervals: (() => void) | null;
}) {
  const text = useCareText();
  return (
    <div className="flex min-h-14 items-center justify-between bg-plate px-5 py-2 @4xl/care:col-span-full @4xl/care:grid @4xl/care:grid-cols-subgrid">
      <h2 className="text-field font-semibold">{uiText("Printer")}</h2>
      {intervals.map(({ care, print_hours }) => (
        <div key={care} aria-hidden className="hidden @4xl/care:block">
          <p className="text-field font-semibold">{careLabel(text, care)}</p>
          <p className="text-xs text-muted-foreground tabular-nums">
            {everyText(text, print_hours)}
          </p>
        </div>
      ))}
      <div className="flex justify-end">
        {onEditIntervals && (
          <Button size="sm" variant="ghost" onClick={onEditIntervals}>
            {text("editIntervals")}
          </Button>
        )}
      </div>
    </div>
  );
}

/** One line for each printer with what it needs, the most pressing first. */
export function CareTable({
  printers,
  care,
  actions,
  onEditIntervals,
}: {
  printers: readonly PrinterRead[];
  care: FleetCare;
  actions: PrinterActions;
  onEditIntervals: (() => void) | null;
}) {
  const text = useCareText();
  const cares = new Map(care.printers.map((entry) => [entry.printer_id, entry]));
  const rows = printers
    .map((printer) => {
      const entry = cares.get(printer.id);
      const statuses = careStatuses(care.intervals, entry);
      return { printer, statuses, printHours: entry?.print_hours ?? 0, need: careNeed(statuses) };
    })
    .toSorted(
      (left, right) =>
        right.need - left.need ||
        right.printHours - left.printHours ||
        left.printer.name.localeCompare(right.printer.name),
    );
  return (
    <section
      aria-label={text("needs")}
      className="@container/care min-w-0 overflow-hidden rounded-lg border border-border bg-card"
    >
      <div className="@4xl/care:grid @4xl/care:grid-cols-[minmax(9rem,1.2fr)_repeat(3,minmax(10rem,1fr))_max-content] @4xl/care:gap-x-8">
        <CareHeader intervals={care.intervals} onEditIntervals={onEditIntervals} />
        <ul className="contents">
          {rows.map(({ printer, statuses, printHours }) => (
            <PrinterRow
              key={printer.id}
              printer={printer}
              statuses={statuses}
              printHours={printHours}
              actions={{
                ...actions,
                onLog: (selected) => actions.onLog(selected, statuses),
              }}
            />
          ))}
        </ul>
      </div>
    </section>
  );
}
