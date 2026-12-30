import { Camera, ChevronRight, Pencil, RefreshCw, Settings, Trash2 } from "lucide-react";
import { useRef, useState } from "react";

import { FleetCardJob, FleetCardReadings, FleetCardUnreachable } from "@/components/fleet-card-job";
import { FleetCardSupplies } from "@/components/fleet-card-supplies";
import { holdOf, isUnreachable, liveStatus, needsSetup } from "@/components/fleet-printer-state";
import type { FleetPrinterRow } from "@/components/fleet-supplies";
import { PrinterProgress } from "@/components/printer-progress";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { upcomingStart } from "@/features/printers/start-schedule";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { Link } from "@/lib/link";
import { currentLocale, uiText } from "@/lib/locale";
import { printerArtwork } from "@/lib/orca-printer-images";
import type { PrinterArtworkPreference } from "@/lib/printer-card-display";
import { isMonitoringOnly, providerAddress, providerLabel } from "@/lib/printer-providers";
import { cn } from "@/lib/utils";
import type { FleetSpoolLevel, PrinterRead } from "@/types";

export function FleetPrinterCard({
  printer,
  row,
  levels,
  artworkPreference,
  grouped,
  onSettings,
  onCamera,
  onRemove,
  onEditModel,
}: {
  printer: PrinterRead;
  row: FleetPrinterRow | undefined;
  levels: ReadonlyMap<string, FleetSpoolLevel>;
  artworkPreference: PrinterArtworkPreference;
  grouped: boolean;
  onSettings: (printer: PrinterRead) => void;
  onCamera?: () => void;
  onRemove: (printer: PrinterRead) => void;
  onEditModel: (printer: PrinterRead) => void;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuPoint, setMenuPoint] = useState<{ x: number; y: number } | null>(null);
  const menuOpener = useRef<HTMLAnchorElement | null>(null);
  const status = liveStatus(printer, row);
  const hold = holdOf(printer, row);
  const unreachable = isUnreachable(printer, row);
  const progress = !unreachable && row?.progress != null ? row.progress * 100 : null;
  const model = printer.model_name || printer.detected_model;
  const facts = printerFacts(printer, row, grouped);
  const Heading = grouped ? "h3" : "h2";
  const artworkUrl = printerArtwork(artworkPreference === "model" ? model : null).imageUrl;
  const openMenu = (point: { x: number; y: number } | null, target: HTMLElement) => {
    menuOpener.current = target.querySelector<HTMLAnchorElement>("a[href]");
    setMenuPoint(point);
    setMenuOpen(true);
  };
  return (
    <DropdownMenu
      open={menuOpen}
      onOpenChange={setMenuOpen}
      portal
      align="start"
      anchorPoint={menuPoint}
      returnFocusRef={menuOpener}
      className={grouped ? "w-104 max-w-full shrink-0" : "min-w-0"}
      aria-label={uiText("Printer actions")}
      contentClassName="w-60 border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <article
          onContextMenu={(event) => {
            event.preventDefault();
            openMenu(
              event.clientX || event.clientY ? { x: event.clientX, y: event.clientY } : null,
              event.currentTarget,
            );
          }}
          onKeyDown={(event) => {
            if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
              event.preventDefault();
              openMenu(null, event.currentTarget);
            }
          }}
          className="group relative flex min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card text-card-foreground duration-fast ease-out hover:border-border-strong motion-safe:transition-transform motion-safe:hover:-translate-y-0.5 motion-safe:active:scale-[0.99] sm:h-56.5"
        >
          <div className="@container/printer-card flex min-h-42.5 flex-1 items-stretch sm:min-h-0">
            {artworkPreference !== "off" && (
              <PrinterCardArtwork
                key={artworkUrl}
                url={artworkUrl}
                model={model}
                dimmed={unreachable}
              />
            )}
            <div className="flex min-w-0 flex-1 flex-col gap-2 px-4 py-3.5 text-xs">
              <div className="min-w-0 space-y-0.5">
                <div className="flex min-w-0 items-center justify-between gap-3">
                  <Heading className="min-w-0 truncate @max-sm/printer-card:line-clamp-2 @max-sm/printer-card:whitespace-normal text-lg leading-tight font-semibold tracking-tight">
                    <Link
                      href={`/printers/${printer.id}`}
                      title={printer.name}
                      className="after:absolute after:inset-0 after:z-10 focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-ring"
                    >
                      {printer.name}
                    </Link>
                  </Heading>
                  <PrinterStatusBadge status={status} />
                </div>
                <p className="truncate text-muted-foreground" title={facts}>
                  {facts}
                </p>
              </div>
              <div className="flex min-w-0 items-start gap-3">
                {unreachable ? (
                  <FleetCardUnreachable
                    needsSetup={needsSetup(printer, status)}
                    error={printer.last_error}
                  />
                ) : (
                  <>
                    <FleetCardJob row={row} status={status} />
                    {row?.telemetry && <FleetCardReadings telemetry={row.telemetry} />}
                  </>
                )}
              </div>
              <div className="mt-auto space-y-1.5">
                {progress !== null && <PrinterProgress value={progress} />}
                <FleetCardNote row={row} hold={hold} />
              </div>
            </div>
          </div>
          <footer className="@container/printer-footer flex h-14 shrink-0 items-center gap-3 border-t border-border px-4 text-xs">
            {unreachable ? (
              <FleetCardLastSeen printer={printer} />
            ) : (
              row && <FleetCardSupplies row={row} levels={levels} />
            )}
            {onCamera && (
              <Button
                variant="outline"
                size="icon-sm"
                className="relative z-20 shrink-0"
                aria-label={uiText("View camera for {value1}", { value1: printer.name })}
                onClick={onCamera}
              >
                <Camera className="size-4" aria-hidden />
              </Button>
            )}
          </footer>
        </article>
      }
    >
      <FleetCardMenu
        printer={printer}
        onChoose={(action) => {
          setMenuOpen(false);
          action?.(printer);
        }}
        onSettings={onSettings}
        onEditModel={onEditModel}
        onRemove={onRemove}
      />
    </DropdownMenu>
  );
}

function printerFacts(printer: PrinterRead, row: FleetPrinterRow | undefined, grouped: boolean) {
  const monitoring = isMonitoringOnly(printer);
  return [
    providerLabel(printer),
    monitoring && uiText("Read-only"),
    monitoring && printer.access.can_admin && providerAddress(printer),
    !grouped && printer.group,
    row?.nozzle_diameter_mm != null &&
      uiText("{value1} mm nozzle", { value1: formatNumber(row.nozzle_diameter_mm) }),
  ]
    .filter(Boolean)
    .join(" · ");
}

type PrinterAction = (printer: PrinterRead) => void;

function FleetCardMenu({
  printer,
  onChoose,
  onSettings,
  onEditModel,
  onRemove,
}: {
  printer: PrinterRead;
  onChoose: (action?: PrinterAction) => void;
  onSettings: PrinterAction;
  onEditModel: PrinterAction;
  onRemove: PrinterAction;
}) {
  const itemClass =
    "flex min-h-9 w-full items-center gap-2.5 rounded-md px-3 py-2 text-left text-sm hover:bg-muted focus-visible:bg-accent focus-visible:outline-none";
  return (
    <>
      <Link
        href={`/printers/${printer.id}`}
        role="menuitem"
        className={itemClass}
        onClick={() => onChoose()}
      >
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
        {uiText("Open page")}
      </Link>
      {printer.access.can_admin && (
        <>
          <button
            type="button"
            role="menuitem"
            className={itemClass}
            onClick={() => onChoose(onSettings)}
          >
            <Settings className="size-4 text-muted-foreground" aria-hidden />
            {uiText("Edit connection")}
          </button>
          <button
            type="button"
            role="menuitem"
            className={itemClass}
            onClick={() => onChoose(onEditModel)}
          >
            <Pencil className="size-4 text-muted-foreground" aria-hidden />
            {uiText("Set model")}
          </button>
          <div role="separator" className="my-1 border-t border-border" />
          <button
            type="button"
            role="menuitem"
            className={`${itemClass} text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10`}
            onClick={() => onChoose(onRemove)}
          >
            <Trash2 className="size-4" aria-hidden />
            {uiText("Remove printer")}
          </button>
        </>
      )}
    </>
  );
}

function FleetCardNote({ row, hold }: { row: FleetPrinterRow | undefined; hold: string | null }) {
  if (row?.failure_suspected)
    return <p className="truncate font-medium text-warning">{uiText("failureAlerts.alert")}</p>;
  if (!row?.next_job_name && !hold) return null;
  const start = upcomingStart(row?.next_start_at);
  return (
    <div className="flex min-w-0 items-baseline justify-between gap-x-3 gap-y-0.5 @max-sm/printer-card:flex-wrap">
      {row?.next_job_name && (
        <p className="min-w-0 truncate" title={row.next_job_name}>
          <span className="text-muted-foreground">{uiText("fleetCard.next")}</span>{" "}
          <span className="font-medium">{row.next_job_name}</span>
          {start && <span className="text-muted-foreground"> {start}</span>}
        </p>
      )}
      {hold && <p className="shrink-0 font-medium text-warning">{hold}</p>}
    </div>
  );
}

function FleetCardLastSeen({ printer }: { printer: PrinterRead }) {
  const seen = parseApiInstant(printer.last_seen_at);
  return (
    <>
      <p className="min-w-0 flex-1 truncate text-muted-foreground">
        {seen
          ? uiText("fleetCard.lastSeen", { when: shortInstant(seen) })
          : uiText("fleetCard.neverSeen")}
      </p>
      {printer.access.can_admin && (
        <Button asChild variant="outline" size="sm" className="relative z-20 shrink-0">
          <Link href={`/printers/${printer.id}?tab=diagnostics`}>
            <RefreshCw aria-hidden className="size-4" />
            {uiText("fleetCard.checkConnection")}
          </Link>
        </Button>
      )}
    </>
  );
}

function shortInstant(instant: Date) {
  const today = instant.toDateString() === new Date().toDateString();
  return new Intl.DateTimeFormat(currentLocale(), {
    ...(!today && { month: "short", day: "numeric" }),
    hour: "numeric",
    minute: "2-digit",
  }).format(instant);
}

function PrinterCardArtwork({
  url,
  model,
  dimmed,
}: {
  url: string;
  model: string | null | undefined;
  dimmed: boolean;
}) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="grid w-20 shrink-0 place-items-center overflow-hidden border-e border-border bg-preview-image-matte px-1.5 dark:bg-muted @xs/printer-card:w-28">
      <img
        src={failed ? printerArtwork(null).imageUrl : url}
        alt={model ? uiText("{value1} printer", { value1: model }) : uiText("Printer")}
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
        className={cn(
          "h-36 w-full object-contain duration-fast ease-out motion-safe:transition-transform motion-safe:group-hover:-translate-y-1 motion-safe:group-active:scale-[0.98]",
          dimmed && "opacity-40",
        )}
      />
    </div>
  );
}
