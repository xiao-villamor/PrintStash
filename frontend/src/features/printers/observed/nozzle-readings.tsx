import { finiteReading } from "@/features/printers/telemetry";
import { MissingReading } from "@/components/ui/missing-reading";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { PrinterSnapshot } from "@/types/printers";
import { useObservedText } from "./text";

const NOZZLE = /^temperature_sensor nozzle T(\d+)$/;

const degrees = (value: number) => `${formatNumber(value, { maximumFractionDigits: 1 })} °C`;

function reportedNozzles(snapshot: PrinterSnapshot) {
  return Object.keys(snapshot)
    .flatMap((key) => {
      const index = NOZZLE.exec(key)?.[1];
      return index === undefined ? [] : [Number(index)];
    })
    .sort((a, b) => a - b)
    .map((index) => {
      const reading = snapshot[`temperature_sensor nozzle T${index}`];
      return {
        index,
        side: reading?.side ?? null,
        temperature: finiteReading(reading?.temperature),
        target: finiteReading(reading?.target),
        active: snapshot.toolhead?.extruder === (index === 0 ? "extruder" : `extruder${index}`),
      };
    });
}

/** Each nozzle of a printer with several. A printer with one shows nothing here. */
export function NozzleReadings({ snapshot }: { snapshot: PrinterSnapshot }) {
  const t = useObservedText();
  const nozzles = reportedNozzles(snapshot);
  if (!t || nozzles.length < 2) return null;
  const inOrder = nozzles.every((nozzle) => nozzle.side)
    ? nozzles.toSorted((a, b) => Number(a.side === "right") - Number(b.side === "right"))
    : nozzles;
  return (
    <ul
      aria-label={t("nozzle.title")}
      className="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-3 border-b border-border pb-2"
    >
      {inOrder.map(({ index, side, temperature, target, active }) => (
        <li key={index} className="min-w-0">
          <p className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
            <span className="font-medium">
              {side ? t(`nozzle.${side}`) : t("nozzle.number", { number: index + 1 })}
            </span>
            {active && <span className="text-foreground">{t("nozzle.active")}</span>}
          </p>
          <p className="font-mono text-lg font-semibold leading-tight tabular-nums">
            {temperature === null ? (
              <MissingReading>{uiText("Unavailable")}</MissingReading>
            ) : (
              degrees(temperature)
            )}
          </p>
          {target !== null && (
            <p className="text-xs text-muted-foreground">
              {uiText("Target {value1}", { value1: degrees(target) })}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}
