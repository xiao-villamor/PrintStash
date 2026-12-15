import { formatCurrency as format, CURRENCY_OPTIONS as options } from "@printstash/domain/currency";
import { formatNumber } from "./format";
import { currentLocale } from "./locale";

export const CURRENCY_OPTIONS = options.map((option) => ({
  code: option.code,
  get label() {
    const name =
      new Intl.DisplayNames(currentLocale(), { type: "currency" }).of(option.code) ?? option.code;
    const suffix = option.label.match(/ (\([^)]*\))$/)?.[0] ?? "";
    return `${option.code} — ${name}${suffix}`;
  },
}));
export type { CurrencyOption } from "@printstash/domain/currency";
export const formatCurrency = (value: number | null | undefined, code: string) =>
  format(value, code, currentLocale());

/**
 * A cost report's decimal amount followed by its currency code, at the
 * currency's own precision. A nonzero amount too small for that precision
 * keeps two significant digits instead of reading as zero.
 */
export function formatReportMoney(value: string | number | null, currency: string) {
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
