import { finiteReading } from "@/features/printers/telemetry";
import { formatDuration, formatNumber } from "@/lib/format";
import type { AmsModel, PrinterSnapshot } from "@/types/printers";
import { useObservedText } from "./text";

const MODEL_NAMES = {
  ams: "AMS",
  ams_lite: "AMS lite",
  ams_lite_a2: "AMS lite",
  ams_2_pro: "AMS 2 Pro",
  ams_ht: "AMS HT",
  ams_3h: "AMS 3H",
  ams_3p: "AMS 3P",
} as const satisfies Record<AmsModel, string>;

/** The air one AMS keeps its spools in. Units report either a percentage or a grade. */
export function AmsCondition({ snapshot, unit }: { snapshot: PrinterSnapshot; unit: string }) {
  const t = useObservedText();
  const reported = snapshot.material_units?.units.find((candidate) => candidate.unit === unit);
  if (!t || !reported) return null;
  const { name, model, humidity_percent, dryness, temperature, drying_minutes } = reported;
  const degrees = finiteReading(temperature);
  const parts = [
    model && model !== "ams" && !name.startsWith(MODEL_NAMES[model]) ? MODEL_NAMES[model] : null,
    humidity_percent !== null
      ? t("ams.humidity", { value: formatNumber(humidity_percent) })
      : dryness !== null
        ? t("ams.dryness", { value: formatNumber(dryness) })
        : null,
    degrees !== null
      ? t("ams.temperature", { value: formatNumber(degrees, { maximumFractionDigits: 0 }) })
      : null,
    drying_minutes ? t("ams.drying", { time: formatDuration(drying_minutes * 60) }) : null,
  ].filter((part) => part !== null);
  if (parts.length === 0) return null;
  return <p className="text-xs text-muted-foreground tabular-nums">{parts.join(" · ")}</p>;
}
