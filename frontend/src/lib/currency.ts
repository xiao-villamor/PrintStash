import * as display from "@printstash/domain/format";
import { formatCurrency as format, CURRENCY_OPTIONS as options } from "@printstash/domain/currency";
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

/** Amounts arrive as decimal strings with up to six fractional digits. */
type Amount = string | number;

/** The currency's standard fractional digits (2 for USD, 0 for JPY, 3 for KWD). */
export function currencyDigits(currency: string) {
  if (!/^[A-Z]{3}$/.test(currency)) return 2;
  return (
    new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions()
      .maximumFractionDigits ?? 2
  );
}

/**
 * Move an integer count of minor units to a decimal string with string
 * arithmetic, so amounts beyond 2^53 keep every digit.
 */
export function minorUnitsToDecimal(minor: string, exponent: number) {
  const match = /^(-?)(\d+)$/.exec(minor);
  if (!match || !Number.isInteger(exponent) || exponent < 0)
    throw new RangeError(`Invalid minor-unit amount: ${minor}`);
  const [, sign, digits] = match;
  if (exponent === 0) return minor;
  const padded = digits.padStart(exponent + 1, "0");
  return `${sign}${padded.slice(0, -exponent)}.${padded.slice(-exponent)}`;
}

function decimal(value: Amount, options: Intl.NumberFormatOptions) {
  const formatter = display.numberFormat(currentLocale(), options);
  // SAFETY: ECMA-402 formats a decimal string exactly; the lib typing omits it.
  return (formatter.format as (value: Amount) => string)(value);
}

function figure(value: Amount, digits: number, rate: boolean) {
  const amount = Number(value);
  if (rate) return decimal(value, { minimumFractionDigits: digits, maximumFractionDigits: 6 });
  // A nonzero amount below the currency's precision keeps two significant
  // digits instead of reading as zero.
  if (amount !== 0 && Math.abs(amount) < 10 ** -digits)
    return decimal(value, { maximumSignificantDigits: 2 });
  return decimal(value, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/**
 * The one money format: the amount at its currency's precision, then the code
 * ("64.91 USD"). A rate (price per gram or per hour) keeps up to six digits.
 * Without a currency the amount is shown alone.
 */
export function formatMoney(
  value: Amount | null | undefined,
  currency: string | null,
  { rate = false }: { rate?: boolean } = {},
) {
  if (value === null || value === undefined || value === "") return "—";
  if (currency === null) return figure(value, 2, rate);
  return `${figure(value, currencyDigits(currency), rate)} ${currency}`;
}

/** An integer amount in minor units, shown in the same format. */
export function formatMinorMoney(minor: string, currency: string, exponent?: number) {
  return formatMoney(minorUnitsToDecimal(minor, exponent ?? currencyDigits(currency)), currency);
}

/**
 * The full stored decimal for a `title`, when the standard precision hides
 * digits ("8.11375 USD" behind "8.11 USD"); otherwise undefined.
 */
export function exactMoneyTitle(value: Amount | null | undefined, currency: string | null) {
  if (value === null || value === undefined || value === "") return undefined;
  const exact = formatMoney(value, currency, { rate: true });
  return exact === formatMoney(value, currency) ? undefined : exact;
}
