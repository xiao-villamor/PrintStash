/** The most marks a day strip draws; longer windows fold consecutive days into one. */
export const MAX_DAY_MARKS = 31;

/** How many days one mark of the strip stands for in a window of `count` days. */
export function daysPerMark(count: number): number {
  return Math.max(1, Math.ceil(count / MAX_DAY_MARKS));
}

/**
 * Real days, counted before any folding: days with a finished print, and those
 * of them where at least one print failed. A daily rate below 1 means a failure.
 */
export function dayCounts(values: readonly (number | null)[]) {
  const printed = values.filter((value): value is number => value !== null);
  return { printed: printed.length, failed: printed.filter((value) => value < 1).length };
}
