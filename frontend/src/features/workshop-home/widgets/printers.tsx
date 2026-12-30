/**
 * The printers the viewer can use, one row each: what it is doing, how far
 * along, and which filament it holds. The Printers page keeps the controls.
 */
import { Printer } from "lucide-react";
import { useId } from "react";
import { PrinterProgress } from "@/components/printer-progress";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { loadedSlotName } from "@/features/printers/slot-banks";
import { SpoolMark } from "@/features/printers/spool-mark";
import { spoolDisplayColor } from "@/features/printers/spool-display";
import { upcomingStart } from "@/features/printers/start-schedule";
import { useAuth } from "@/lib/auth-context";
import { formatDuration, formatNumber } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import type { FleetSummary, PrinterStatus } from "@/types";
import { Note, Panel, PanelLink, ReadError } from "../panel";
import { useWorkshopPrinters } from "../reads";
import { WidgetLoading } from "./row-link";

type FleetRow = FleetSummary["printers"][number];

const PRINTER_LIMIT = 12;

/** Busy printers first, then the ones that need a look, then the idle and the absent. */
const STATUS_ORDER = {
  printing: 0,
  paused: 1,
  error: 2,
  ready: 3,
  unknown: 4,
  offline: 5,
} satisfies Record<PrinterStatus, number>;

function isPrinterStatus(value: string): value is PrinterStatus {
  return Object.hasOwn(STATUS_ORDER, value);
}

/** The summary reports status as free text; a word Home does not know reads as unknown. */
function printerStatus(value: string): PrinterStatus {
  return isPrinterStatus(value) ? value : "unknown";
}

export function PrintersWidget() {
  const { t } = useI18n();
  const { user } = useAuth();
  const summary = useWorkshopPrinters();
  if (summary.isError) {
    return (
      <Panel title={t("nav.printers")}>
        <ReadError
          message={t("workshop.printersUnavailable")}
          retry={() => void summary.refetch()}
        />
      </Panel>
    );
  }
  if (!summary.data) {
    return (
      <Panel title={t("nav.printers")}>
        <WidgetLoading />
      </Panel>
    );
  }
  const fleet = summary.data;
  if (fleet.total_printers === 0) {
    return (
      <Panel
        title={t("nav.printers")}
        action={
          user?.is_superuser ? <PanelLink href="/printers" label={t("nav.printers")} /> : undefined
        }
      >
        <Note icon={Printer}>
          {user?.is_superuser ? t("workshop.noPrinters") : t("workshop.noSharedPrinters")}
        </Note>
      </Panel>
    );
  }
  const rows = [...fleet.printers]
    .sort(
      (a, b) =>
        STATUS_ORDER[printerStatus(a.status)] - STATUS_ORDER[printerStatus(b.status)] ||
        a.name.localeCompare(b.name),
    )
    .slice(0, PRINTER_LIMIT);
  // Active jobs also include uploads and pauses. Count the printers actually
  // printing before the widget takes its display slice.
  const printing = fleet.printers.filter((printer) => printer.status === "printing").length;
  const status = [
    t("workshop.printingCount", {
      value1: formatNumber(printing),
      count: printing,
    }),
    t("workshop.queuedCount", {
      value1: formatNumber(fleet.queued_jobs),
      count: fleet.queued_jobs,
    }),
  ].join(" · ");
  return (
    <Panel
      title={t("nav.printers")}
      status={status}
      action={
        <PanelLink
          href="/printers"
          label={t("workshop.allPrinters", { value1: formatNumber(fleet.total_printers) })}
        />
      }
    >
      {/* The rows share the cell's height, so a short fleet fills its widget instead of leaving a gap. */}
      <div className="@container/fleet relative h-full overflow-x-auto">
        <table className="w-full text-sm @min-[43rem]/fleet:h-full">
          <thead className="@max-[43rem]/fleet:sr-only">
            <tr className="h-9 border-b border-border text-xs text-muted-foreground">
              <th scope="col" className="px-4 py-2 text-start font-medium">
                {t("Printer")}
              </th>
              <th scope="col" className="px-3 py-2 text-start font-medium">
                {t("Status")}
              </th>
              <th scope="col" className="px-3 py-2 text-start font-medium">
                {t("workshop.job")}
              </th>
              <th scope="col" className="w-44 px-3 py-2 text-start font-medium">
                {t("workshop.progress")}
              </th>
              <th scope="col" className="px-4 py-2 text-start font-medium">
                {t("Filaments")}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((row) => (
              <PrinterRow key={row.printer_id} row={row} />
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function PrinterRow({ row }: { row: FleetRow }) {
  const { t } = useI18n();
  const nameId = useId();
  const status = printerStatus(row.status);
  const slots = row.loaded_material_slots ?? [];
  const startsAt = upcomingStart(row.next_start_at);
  const running = row.current_job_name !== null && row.progress !== null;
  return (
    <tr className="hover:bg-muted/40 @max-[43rem]/fleet:grid @max-[43rem]/fleet:grid-cols-[minmax(0,1fr)_auto] @max-[43rem]/fleet:items-center @max-[43rem]/fleet:gap-2 @max-[43rem]/fleet:px-4 @max-[43rem]/fleet:py-3 @max-[43rem]/fleet:[&>*]:p-0">
      <th
        scope="row"
        className="min-w-0 px-4 py-2.5 text-start font-medium @min-[43rem]/fleet:max-w-56"
      >
        <Link
          id={nameId}
          href={`/printers/${row.printer_id}`}
          className="block truncate rounded-sm hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {row.name}
        </Link>
        {row.group && (
          <span className="block truncate text-xs font-normal text-muted-foreground">
            {row.group}
          </span>
        )}
      </th>
      <td className="px-3 py-2.5">
        <PrinterStatusBadge status={status} />
      </td>
      <td className="min-w-0 px-3 py-2.5 text-xs @min-[43rem]/fleet:max-w-64 @min-[43rem]/fleet:text-sm">
        {row.current_job_name ? (
          <span className="block truncate">{row.current_job_name}</span>
        ) : (
          <span className="block truncate text-muted-foreground">
            {row.next_job_name
              ? t("workshop.nextJob", { value1: row.next_job_name })
              : t("workshop.noJob")}
            {startsAt && <span className="block text-xs">{startsAt}</span>}
          </span>
        )}
      </td>
      <td className="px-3 py-2.5 @max-[43rem]/fleet:col-span-full @max-[43rem]/fleet:row-start-3">
        {running ? (
          <div className="grid gap-1">
            <PrinterProgress value={(row.progress ?? 0) * 100} labelledBy={nameId} />
            <span className="flex justify-between gap-2 text-xs text-muted-foreground tabular-nums">
              <span>
                {formatNumber(row.progress ?? 0, { style: "percent", maximumFractionDigits: 0 })}
              </span>
              {row.remaining_minutes != null && (
                <span>
                  {t("workshop.timeLeft", { value1: formatDuration(row.remaining_minutes * 60) })}
                </span>
              )}
            </span>
          </div>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </td>
      <td className="px-4 py-2.5 @max-[43rem]/fleet:max-w-24 @max-[43rem]/fleet:wrap-anywhere">
        {slots.length === 0 ? (
          <span className="text-xs text-muted-foreground">{t("workshop.noFilament")}</span>
        ) : (
          <ul className="flex flex-wrap items-center gap-1.5">
            {slots.map((slot) => {
              const color = spoolDisplayColor(slot.color_hex);
              const name = [
                slot.spool_name ?? loadedSlotName(slot).full,
                slot.material_type,
                color?.label,
              ]
                .filter(Boolean)
                .join(" · ");
              return (
                <li key={slot.slot_key} title={name} className="flex items-center gap-1">
                  <SpoolMark color={color?.hex ?? null} percent={null} className="size-4" />
                  {slots.length <= 2 ? (
                    <span className="text-xs text-muted-foreground">
                      {slot.material_type ?? loadedSlotName(slot).place}
                    </span>
                  ) : (
                    <span className="sr-only">{name}</span>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </td>
    </tr>
  );
}
