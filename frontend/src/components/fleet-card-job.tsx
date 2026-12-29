import type { FleetPrinterRow } from "@/components/fleet-supplies";
import { PrinterProgress } from "@/components/printer-progress";
import { finishTime, useObservedText } from "@/features/printers/observed";
import { formatNumber } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import type { PrinterStatus } from "@/types";

/** What a printer of the fleet runs now, how far it is and when it ends. */
export function FleetCardJob({
  row,
  status,
}: {
  row: FleetPrinterRow | undefined;
  status: PrinterStatus;
}) {
  const t = useObservedText();
  const progress = row?.progress == null ? null : row.progress * 100;
  const finish = status === "printing" ? finishTime(row?.remaining_minutes) : null;
  return (
    <div className="min-w-0 flex-1 space-y-1.5">
      <div className="flex min-h-5 items-center justify-between gap-2">
        <span className="min-w-0 wrap-anywhere text-muted-foreground">{uiText("Current job")}</span>
        {progress !== null && (
          <span className="shrink-0 font-mono text-sm font-semibold tabular-nums">
            {formatNumber(progress, { maximumFractionDigits: 0 })}%
          </span>
        )}
      </div>
      <p
        className="min-h-[2lh] line-clamp-2 wrap-anywhere text-sm font-semibold"
        title={row?.current_job_name ?? undefined}
      >
        {row?.current_job_name ??
          (row?.current_job_id != null
            ? knownUiText(status)
            : row
              ? uiText("No active print")
              : "—")}
      </p>
      <div className="h-1.5">{progress !== null && <PrinterProgress value={progress} />}</div>
      {t && finish && (
        <p className="text-muted-foreground">
          {t("finish.label")} <span className="font-mono tabular-nums">{finish}</span>
        </p>
      )}
    </div>
  );
}
