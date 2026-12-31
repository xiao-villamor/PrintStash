/**
 * Local calendar days as the date pickers store them: `YYYY-MM-DD`, read in
 * the reader's own time zone so a day never shifts across midnight UTC.
 */

/** A local calendar date as `YYYY-MM-DD`. */
export function dayKey(value: Date) {
  const year = String(value.getFullYear()).padStart(4, "0");
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** Whether `value` names a real calendar day, such as `2026-02-28` but not `2026-02-30`. */
export function isDayKey(value: string) {
  const match = DAY.exec(value);
  if (!match) return false;
  return dayKey(parseDay(value)) === value;
}

/** Local midnight of a `YYYY-MM-DD` day. */
export function parseDay(value: string) {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year, month - 1, day);
}

export function addDays(value: Date, days: number) {
  const next = new Date(value);
  next.setDate(next.getDate() + days);
  return next;
}

/** Local midnight of the day `now` falls on. */
export function startOfDay(now: Date) {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate());
}

/** Sunday-first calendars for the locales that read them that way; Monday elsewhere. */
export function firstWeekday(locale: string) {
  return /^(en|ja)\b/.test(locale) && locale !== "en-GB" ? 0 : 1;
}

/** One month as rows of weeks, padded with nulls before the first day and after the last. */
export function monthGrid(month: Date, firstDay: number) {
  const first = new Date(month.getFullYear(), month.getMonth(), 1);
  const length = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
  const lead = (first.getDay() - firstDay + 7) % 7;
  const cells: (Date | null)[] = Array.from({ length: lead }, () => null);
  for (let day = 1; day <= length; day += 1)
    cells.push(new Date(month.getFullYear(), month.getMonth(), day));
  while (cells.length % 7) cells.push(null);
  return Array.from({ length: cells.length / 7 }, (_, row) => cells.slice(row * 7, row * 7 + 7));
}

export interface DayRange {
  start: string;
  /** The last day, inclusive; null while the second pick is pending. */
  through: string | null;
}

/** The first pick starts a new range; the second closes it, in either order. */
export function pickRangeDay(range: DayRange, day: string): DayRange {
  if (range.through !== null) return { start: day, through: null };
  if (day < range.start) return { start: day, through: range.start };
  return { start: range.start, through: day };
}
