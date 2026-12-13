import type { TariffBand, TariffCalendar, TariffRevision } from "@/lib/api/energy-tariffs";
import { parseApiInstant } from "@/lib/format";
import { tariffText as t, weekdays } from "./text";

export interface DraftPeriod {
  id: number;
  end: string;
  price: string;
}

interface DraftException {
  id: number;
  day: string;
  periods: DraftPeriod[];
}

/** A selection keeps only one day's controls mounted. */
export type DaySelection = `week:${number}` | `exception:${number}`;

export interface CalendarDraft {
  currency: string;
  zone: string;
  week: DraftPeriod[][];
  exceptions: DraftException[];
}

export function dayName(draft: CalendarDraft, selection: DaySelection, locale: string) {
  const index = weekdays.findIndex((_, position) => selection === `week:${position}`);
  if (index >= 0) return t(weekdays[index]);
  const position = draft.exceptions.findIndex(({ id }) => selection === `exception:${id}`);
  const date = parseApiInstant(`${draft.exceptions[position]?.day}T00:00:00Z`);
  return date
    ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(date)
    : t("exception", { number: position + 1 });
}

export function minuteLabel(minute: number): string {
  const hour = String(Math.floor(minute / 60)).padStart(2, "0");
  const remainder = String(minute % 60).padStart(2, "0");
  return `${hour}:${remainder}`;
}

function minuteValue(text: string): number | null {
  const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(text);
  if (text === "24:00") return 1440;
  return match ? 60 * Number(match[1]) + Number(match[2]) : null;
}

export function blankDay(): DraftPeriod[] {
  return [{ id: 0, end: "24:00", price: "" }];
}

function draftPeriods(bands: TariffBand[]): DraftPeriod[] {
  return bands
    .toSorted((a, b) => a.start_minute - b.start_minute)
    .map((band, id) => ({
      id,
      end: minuteLabel(band.end_minute),
      price: band.rate_per_kwh,
    }));
}

export function createDraft(revision: TariffRevision | null): CalendarDraft {
  if (revision?.kind !== "calendar") {
    return {
      currency: "",
      zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      week: weekdays.map(blankDay),
      exceptions: [],
    };
  }
  return {
    currency: revision.currency,
    zone: revision.zone,
    week: revision.weekdays.map(draftPeriods),
    exceptions: revision.exceptions.map(({ day, bands }, id) => ({
      id,
      day,
      periods: draftPeriods(bands),
    })),
  };
}

export function splitPeriod(periods: DraftPeriod[]): DraftPeriod[] | null {
  for (let index = periods.length - 1; index >= 0; index--) {
    const period = periods[index];
    const start = minuteValue(periods[index - 1]?.end ?? "00:00");
    const end = minuteValue(period.end);
    if (start !== null && end !== null && end - start >= 2) {
      return [
        ...periods.slice(0, index),
        { ...period, end: minuteLabel(start + Math.floor((end - start) / 2)) },
        { ...period, id: Math.max(...periods.map((item) => item.id)) + 1 },
        ...periods.slice(index + 1),
      ];
    }
  }
  return null;
}

export function writeInstant(value: string, original: string | null): string | null {
  if (!value) return null;
  if (original && value === effectiveInputValue(original)) return original;
  return new Date(`${value}Z`).toISOString();
}

export function effectiveInputValue(instant: string | null): string {
  return parseApiInstant(instant)?.toISOString().slice(0, 19).replace(/:00$/, "") ?? "";
}

function bandsFor(periods: DraftPeriod[]): TariffBand[] | null {
  let start = 0;
  const bands: TariffBand[] = [];
  for (const period of periods) {
    const end = minuteValue(period.end);
    const price = period.price.trim().replace(",", ".").replace(/^\./, "0.");
    if (end === null || end <= start || !/^\d{1,19}(?:\.\d{1,6})?$/.test(price)) return null;
    bands.push({ start_minute: start, end_minute: end, rate_per_kwh: price });
    start = end;
  }
  return start === 1440 ? bands : null;
}

type CalendarResult =
  | { kind: "calendar"; calendar: TariffCalendar }
  | { kind: "invalidPeriods" | "duplicateDate"; selection: DaySelection };

export function calendarFor(draft: CalendarDraft): CalendarResult {
  const week: TariffBand[][] = [];
  for (const [index, periods] of draft.week.entries()) {
    const bands = bandsFor(periods);
    if (!bands) return { kind: "invalidPeriods", selection: `week:${index}` };
    week.push(bands);
  }
  const exceptions: TariffCalendar["exceptions"] = [];
  const dates = new Set<string>();
  for (const exception of draft.exceptions) {
    const selection = `exception:${exception.id}` as const;
    if (!exception.day || dates.has(exception.day)) return { kind: "duplicateDate", selection };
    const bands = bandsFor(exception.periods);
    if (!bands) return { kind: "invalidPeriods", selection };
    dates.add(exception.day);
    exceptions.push({ day: exception.day, bands });
  }
  return {
    kind: "calendar",
    calendar: {
      currency: draft.currency.trim().toUpperCase(),
      zone: draft.zone.trim(),
      weekdays: week,
      exceptions,
    },
  };
}
