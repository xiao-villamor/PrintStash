/**
 * How Statistics reads a figure: the change against the period before and
 * whether it is good news, a reading's number apart from its unit, and named
 * groups ranked before unnamed ones. Components in `components/statistics`
 * draw these readings.
 */
import { formatDuration, formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { Change } from "@/lib/statistics-overview";

/** Whether a rise is good news (success rate), bad news (cost), or neither. */
export type Better = "up" | "down" | "neither";

export function changeText(change: Change) {
  const sign = change.amount > 0 ? "+" : change.amount < 0 ? "−" : "";
  const amount = formatNumber(Math.abs(change.amount), { maximumFractionDigits: 1 });
  return change.unit === "points" ? `${sign}${amount} pp` : `${sign}${amount}%`;
}

export function changeVerdict(change: Change, better: Better): "good" | "bad" | "neutral" {
  if (change.trend === "flat" || better === "neither") return "neutral";
  return change.trend === better ? "good" : "bad";
}

/**
 * A formatted reading split into its number and a trailing unit, so the unit
 * can read smaller: "12.4 kg" → "12.4" and "kg", "87.5%" → "87.5" and "%".
 * A reading that leads with its unit, such as "$5.48", stays whole.
 */
export function splitUnit(shown: string): SplitReading {
  const match = /^([-+−±]?[\d.,'’\s\u00a0\u202f]*\d)(\s?)([^\d\s][^\d]*)$/u.exec(shown);
  if (!match?.[1] || !match[3]) return { number: shown, space: "", unit: null };
  return { number: match[1], space: match[2] ?? "", unit: match[3] };
}

/** Hours of printing. Under an hour it reads in minutes or seconds, so a short print is not "0 h". */
export function hoursText(hours: number, maximumFractionDigits: 0 | 1) {
  const seconds = Math.round(hours * 3600);
  return seconds > 0 && seconds < 3600
    ? formatDuration(seconds)
    : `${formatNumber(hours, { maximumFractionDigits })} h`;
}

/** The time that finished prints took; null when none of them recorded one. */
export function printTimeText(seconds: number, prints: number) {
  return seconds === 0 && prints > 0 ? null : formatDuration(seconds);
}

/** Says how many finished prints no Model can claim; null when there are none to mention. */
export function withoutModelText(count: number | null) {
  return count ? uiText("stats.printsWithoutModel", { count: formatNumber(count) }) : null;
}

/** A reading's number, the space it had before its unit, and the unit if it trails. */
export interface SplitReading {
  number: string;
  space: string;
  unit: string | null;
}

/** Rows whose group has a name first, in their order; unnamed groups after them. */
export function namedFirst<Row extends { unknown?: boolean }>(rows: readonly Row[]): Row[] {
  return [...rows.filter((row) => !row.unknown), ...rows.filter((row) => row.unknown)];
}

/** A fraction as a bar draws it: nothing when unknown or zero, a visible sliver at least. */
export function barFraction(fraction: number | null) {
  return fraction === null || fraction <= 0 ? 0 : Math.max(0.02, Math.min(1, fraction));
}
