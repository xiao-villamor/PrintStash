import type { CountCoverage } from "@/lib/api/cost-reports";
import { formatEnergy } from "@/lib/electricity";
import { formatDuration, formatNumber } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { reportText as t } from "./text";

/** A report's energy decimal, in the app's one electricity format. */
export function energyText(value: string | number | null) {
  return value === null ? "—" : formatEnergy(value);
}

export function valueText(value: string | number | null, unit?: string) {
  if (value === null) return "—";
  const amount = Number(value);
  if (unit === "s")
    return amount > 0 && amount < 1 ? "< " + formatDuration(1) : formatDuration(Math.round(amount));
  if (!unit) return formatNumber(amount);
  // Keep the original decimal in receipts. Summary figures use displayMoney.
  return `${value} ${unit}`;
}

export function displayMoney(value: string | number | null, currency: string) {
  if (value === null) return "—";
  const amount = Number(value);
  const digits =
    new Intl.NumberFormat(currentLocale(), { style: "currency", currency }).resolvedOptions()
      .maximumFractionDigits ?? 2;
  const options =
    amount !== 0 && Math.abs(amount) < 10 ** -digits
      ? { maximumSignificantDigits: 2 }
      : { minimumFractionDigits: digits, maximumFractionDigits: digits };
  return `${formatNumber(amount, options)} ${currency}`;
}

export function coverageText(
  { n, eligible }: CountCoverage,
  key: "of" | "priced" | "recorded" = "of",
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
