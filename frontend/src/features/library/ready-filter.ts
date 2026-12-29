import type { ReadyFilter } from "@/types/ready-filter";

const HOUR = 3600;
const MIN_SECONDS = 60;
const MAX_SECONDS = 2 ** 31 - 1;

/** The limits offered by name; any other one is typed in hours. */
export const READY_LIMITS = [HOUR, 3 * HOUR, 8 * HOUR] as const;

export const ANY_READY: ReadyFilter = { printer_id: null, within_s: null };

function wholeNumber(value: string | null, least: number): number | null {
  if (value === null || !/^\d+$/.test(value)) return null;
  const number = Number(value);
  return number >= least && number <= MAX_SECONDS ? number : null;
}

/** `ready` is `any` or a printer id; anything else leaves the filter off. */
export function readReadyFilter(params: URLSearchParams): ReadyFilter | null {
  const requested = params.get("ready");
  const printer = wholeNumber(requested, 1);
  if (requested !== "any" && printer === null) return null;
  return { printer_id: printer, within_s: wholeNumber(params.get("ready_within"), MIN_SECONDS) };
}

export function writeReadyFilter(params: URLSearchParams, ready: ReadyFilter | null): void {
  const values = {
    ready: ready && String(ready.printer_id ?? "any"),
    ready_within: ready?.within_s == null ? null : String(ready.within_s),
  };
  for (const [key, value] of Object.entries(values)) {
    if (value === null) params.delete(key);
    else if (params.getAll(key).join() !== value) params.set(key, value);
  }
}

/** Hours as typed, or null when they are not a limit the server accepts. */
export function limitFromHours(hours: number | null): number | null {
  if (hours === null) return null;
  const seconds = Math.round(hours * HOUR);
  return seconds >= MIN_SECONDS && seconds <= MAX_SECONDS ? seconds : null;
}

export function hoursOfLimit(seconds: number): number {
  return Math.round((seconds / HOUR) * 100) / 100;
}
