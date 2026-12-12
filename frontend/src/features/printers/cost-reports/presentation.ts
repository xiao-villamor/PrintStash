import type { CountCoverage } from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { reportText as t } from "./text";

export function valueText(value: string | number | null, unit?: string) {
  if (value === null) return t("unknown");
  // Decimal strings are the audit values. Keep their precision and sign.
  const text = String(value);
  return unit ? `${text} ${unit}` : text;
}

export function coverageText({ n, eligible }: CountCoverage) {
  return `${formatNumber(n)}/${formatNumber(eligible)}`;
}

export function timestamp(value: string, timeZone: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    second: "numeric",
    timeZone,
    timeZoneName: "short",
  }).format(new Date(value));
}
