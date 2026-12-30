import { WifiOff } from "lucide-react";

import type { FleetPrinterRow } from "@/components/fleet-supplies";
import { finishTime, useObservedText } from "@/features/printers/observed";
import { formatNumber } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import type { FleetPrinterTelemetry, PrinterStatus } from "@/types";

export function FleetCardJob({
  row,
  status,
}: {
  row: FleetPrinterRow | undefined;
  status: PrinterStatus;
}) {
  const t = useObservedText();
  const finish = status === "printing" ? finishTime(row?.remaining_minutes) : null;
  const name =
    row?.current_job_name ??
    (row?.current_job_id != null ? knownUiText(status) : row ? uiText("No active print") : "—");
  return (
    <div className="min-w-0 flex-1 space-y-0.5">
      <p className="text-muted-foreground">{uiText("Current job")}</p>
      <p
        className="truncate text-sm font-semibold @max-sm/printer-card:line-clamp-2 @max-sm/printer-card:whitespace-normal wrap-anywhere"
        title={row?.current_job_name ?? undefined}
      >
        {name}
      </p>
      {(row?.progress != null || finish) && (
        <p className="flex flex-wrap gap-x-2 text-muted-foreground">
          {row?.progress != null && (
            <span className="font-semibold tabular-nums text-foreground">
              {formatNumber(row.progress * 100, { maximumFractionDigits: 0 })}%
            </span>
          )}
          {t && finish && (
            <span>
              <span>{t("finish.label")}</span> <span className="tabular-nums">{finish}</span>
            </span>
          )}
        </p>
      )}
    </div>
  );
}

export function FleetCardUnreachable({
  needsSetup,
  error,
}: {
  needsSetup: boolean;
  error: string | null | undefined;
}) {
  return (
    <div className="min-w-0 flex-1 space-y-1">
      <p className="flex items-center gap-2 text-sm font-semibold text-warning">
        <WifiOff aria-hidden className="size-4 shrink-0" />
        {uiText("fleetCard.unreachable")}
      </p>
      <p className="text-sm" title={error ?? undefined}>
        {uiText(needsSetup ? "fleetCard.checkSetup" : "fleetCard.checkPower")}
      </p>
    </div>
  );
}

export function FleetCardReadings({ telemetry }: { telemetry: FleetPrinterTelemetry }) {
  const readings = [
    { label: uiText("Nozzle"), value: telemetry.nozzle_c, unit: " °C" },
    { label: uiText("Bed"), value: telemetry.bed_c, unit: " °C" },
    {
      label: uiText("Fan"),
      value: telemetry.part_fan_speed == null ? null : telemetry.part_fan_speed * 100,
      unit: "%",
    },
  ].flatMap(({ value, ...reading }) => (value == null ? [] : [{ ...reading, value }]));
  if (!readings.length) return null;
  return (
    <dl className="grid w-28 shrink-0 content-start gap-y-0.5 border-s border-border ps-3">
      {readings.map(({ label, value, unit }) => (
        <div key={label} className="flex items-baseline justify-between gap-1.5">
          <dt className="min-w-0 truncate text-muted-foreground">{label}</dt>
          <dd className="font-mono font-medium whitespace-nowrap tabular-nums">
            {formatNumber(value, { maximumFractionDigits: 0 })}
            {unit}
          </dd>
        </div>
      ))}
    </dl>
  );
}
