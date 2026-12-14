import type { CountCoverage } from "@/lib/api/cost-reports";
import { formatDuration, formatNumber } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { reportText as t } from "./text";

export function valueText(value: string | number | null, unit?: string) {
  if (value === null) return "—";
  const amount = Number(value);
  if (unit === "s")
    return amount > 0 && amount < 1 ? "< " + formatDuration(1) : formatDuration(Math.round(amount));
  if (unit === "kWh") {
    if (amount > 0 && amount < 0.00001) return "< " + formatNumber(0.01) + " Wh";
    const small = amount > 0 && amount < 1;
    return (
      formatNumber(small ? amount * 1000 : amount, { maximumSignificantDigits: 3 }) +
      (small ? " Wh" : " kWh")
    );
  }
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
