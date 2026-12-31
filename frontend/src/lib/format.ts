import * as display from "@printstash/domain/format";
import { currentLocale, uiText } from "./locale";

/** SQLite can omit the UTC offset when serializing API timestamps. */
export function parseApiInstant(value: string | null | undefined): Date | null {
  return instantParts(value)?.date ?? null;
}

function instantParts(value: string | null | undefined) {
  if (!value) return null;
  const iso = value.replace(" ", "T");
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$/.exec(iso);
  if (!match) return null;
  const [, time, fraction = "", offset = "Z"] = match;
  const milliseconds = fraction.slice(0, 3).padEnd(3, "0");
  const date = new Date(`${time}.${milliseconds}${offset}`);
  if (!Number.isFinite(date.getTime())) return null;
  return { date, submillis: fraction.slice(3, 6).padEnd(3, "0") };
}

export function isEarlierApiInstant(candidate: string, reference: string): boolean {
  const left = instantParts(candidate);
  const right = instantParts(reference);
  if (!left || !right) return false;
  return left.date.getTime() === right.date.getTime()
    ? left.submillis < right.submillis
    : left.date < right.date;
}

export const formatBytes = (value: number | null | undefined) =>
  display.formatBytes(value, currentLocale());
export const formatDuration = (value: number | null | undefined) =>
  display.formatDuration(value, currentLocale());
/** An estimate in whole minutes, without seconds nobody measured. */
export const formatMinutes = (minutes: number) =>
  minutes >= 60
    ? formatDuration(minutes * 60)
    : formatNumber(minutes, { style: "unit", unit: "minute", unitDisplay: "narrow" });
export const formatCardDuration = (value: number | null | undefined) =>
  display.formatDuration(value, currentLocale(), {
    hour: uiText("card.durationHour"),
    minute: uiText("card.durationMinute"),
    second: uiText("card.durationSecond"),
  });
export const formatMillimeters = (value: number | null | undefined) =>
  display.formatMillimeters(value, currentLocale());
export const formatPercent = (value: number | null | undefined) =>
  display.formatPercent(value, currentLocale());
export const formatGrams = (value: number | null | undefined) =>
  display.formatGrams(value, currentLocale());
export const formatTemperature = (value: number | null | undefined) =>
  display.formatTemperature(value, currentLocale());
export const formatCost = (value: number | null | undefined) =>
  display.formatCost(value, currentLocale());
export const timeAgo = (value: string) => display.timeAgo(value, currentLocale());
export const timeAgoShort = (value: string) => display.timeAgoShort(value, currentLocale());

export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
  return display.numberFormat(currentLocale(), options).format(value);
}

/** Either decimal separator is valid. Existing values can use scientific notation. */
export function parseDecimalInput(value: string): number | null {
  const text = value.trim();
  if (!/^(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?$/.test(text)) return null;
  const parsed = Number(text.replace(",", "."));
  return Number.isFinite(parsed) ? parsed : null;
}

export const formatCalendarDate = (value: string) =>
  display.formatCalendarDate(value, currentLocale());
