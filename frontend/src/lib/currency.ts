import * as display from "@printstash/domain/format";
import { CURRENCY_OPTIONS as options } from "@printstash/domain/currency";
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

/** Amounts arrive as decimal strings with up to six fractional digits. */
type Amount = string | number;

/** Whether `Intl` can name the currency; a stored code can be anything the user typed. */
function namesCurrency(currency: string) {
  return /^[A-Z]{3}$/.test(currency);
}

/** The currency's standard fractional digits (2 for USD, 0 for JPY, 3 for KWD). */
export function currencyDigits(currency: string) {
  if (!namesCurrency(currency)) return 2;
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

const SUM_DIGITS = 6;

/**
 * Add decimal amounts exactly, as the API stores them (up to six fractional
 * digits). Null when any amount is unknown, so a column total never hides a gap.
 */
export function sumAmounts(values: readonly (string | null | undefined)[]) {
  let total = 0n;
  for (const value of values) {
    if (value === null || value === undefined || value === "") return null;
    const match = /^(-?)(\d+)(?:\.(\d{1,6}))?$/.exec(value);
    if (!match) throw new RangeError(`Invalid amount: ${value}`);
    const [, sign, whole, fraction = ""] = match;
    const units = BigInt(whole + fraction.padEnd(SUM_DIGITS, "0"));
    total += sign ? -units : units;
  }
  return minorUnitsToDecimal(total.toString(), SUM_DIGITS);
}

function decimal(value: Amount, options: Intl.NumberFormatOptions) {
  const formatter = display.numberFormat(currentLocale(), options);
  // SAFETY: ECMA-402 formats a decimal string exactly; the lib typing omits it.
  return (formatter.format as (value: Amount) => string)(value);
}

/** How many digits an amount shows, given the digits its currency uses. */
function precision(value: Amount, digits: number, rate: boolean): Intl.NumberFormatOptions {
  const amount = Number(value);
  if (rate) return { minimumFractionDigits: digits, maximumFractionDigits: 6 };
  // A nonzero amount below the currency's precision keeps two significant
  // digits instead of reading as zero.
  if (amount !== 0 && Math.abs(amount) < 10 ** -digits) return { maximumSignificantDigits: 2 };
  return { minimumFractionDigits: digits, maximumFractionDigits: digits };
}

function missing(value: Amount | null | undefined): value is null | undefined | "" {
  return value === null || value === undefined || value === "";
}

/**
 * The one money format: the amount at its currency's precision with the
 * currency's own sign, placed as the reader's language places it ("$64.91",
 * "64,91 €"). A rate (price per gram or per hour) keeps up to six digits.
 * Without a currency the amount is shown alone.
 */
export function formatMoney(
  value: Amount | null | undefined,
  currency: string | null,
  { rate = false }: { rate?: boolean } = {},
) {
  if (missing(value)) return "—";
  if (currency === null) return decimal(value, precision(value, 2, rate));
  const digits = precision(value, currencyDigits(currency), rate);
  return namesCurrency(currency)
    ? decimal(value, { ...digits, style: "currency", currency })
    : `${decimal(value, digits)} ${currency}`.trim();
}

/** The amount alone, for a column whose heading already names the currency. */
export function formatAmount(value: Amount | null | undefined, currency: string | null) {
  if (missing(value)) return "—";
  return decimal(value, precision(value, currency === null ? 2 : currencyDigits(currency), false));
}

/** An integer amount in minor units, shown in the same format. */
export function formatMinorMoney(minor: string, currency: string, exponent?: number) {
  return formatMoney(minorUnitsToDecimal(minor, exponent ?? currencyDigits(currency)), currency);
}

/**
 * The full stored decimal for a `title`, when the standard precision hides
 * digits ("$8.11375" behind "$8.11"); otherwise undefined.
 */
export function exactMoneyTitle(value: Amount | null | undefined, currency: string | null) {
  if (missing(value)) return undefined;
  const exact = formatMoney(value, currency, { rate: true });
  return exact === formatMoney(value, currency) ? undefined : exact;
}
