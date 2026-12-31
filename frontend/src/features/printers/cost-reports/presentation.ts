import type { CountCoverage } from "@/lib/api/cost-reports";
import { formatEnergy, formatEnergyTotal } from "@/lib/electricity";
import { formatDuration, formatNumber } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { reportText as t } from "./text";

/** A report's energy decimal, in the app's one electricity format. */
export function energyText(value: string | number | null) {
  return value === null ? "—" : formatEnergy(value);
}

/** The energy of many prints, rounded for a figure or a table of outcomes. */
export function energyTotalText(value: string | number | null) {
  return value === null ? "—" : formatEnergyTotal(value);
}

/** A count, or a duration in seconds. Money goes through `formatMoney`. */
export function valueText(value: string | number | null, unit?: "s") {
  if (value === null) return "—";
  const amount = Number(value);
  if (unit === "s")
    return amount > 0 && amount < 1 ? "< " + formatDuration(1) : formatDuration(Math.round(amount));
  return formatNumber(amount);
}

export function coverageText(
  { n, eligible }: CountCoverage,
  key: "of" | "priced" | "filamentPriced" | "recorded" = "of",
) {
  return eligible ? t(key, { n: formatNumber(n), total: formatNumber(eligible) }) : "—";
}

export function timestamp(value: string, timeZone: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    timeZone,
    timeZoneName: "short",
  }).format(new Date(value));
}
