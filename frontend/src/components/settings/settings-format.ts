import { formatNumber, parseApiInstant, timeAgo } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";

/**
 * Resolve a `<select>` value back to the literal union it came from. The DOM hands
 * back the option's value as a plain string, so matching it against the option list
 * recovers the domain type without asserting. The fallback is only reachable if the
 * rendered `<option>`s ever drift from the list passed here.
 */
export function selectedOption<T extends number | string>(
  options: readonly [T, ...T[]],
  value: number | string,
): T {
  return options.find((option) => option === value) ?? options[0];
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "...";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** exponent;
  return `${formatNumber(value, { maximumFractionDigits: value >= 10 || exponent === 0 ? 0 : 1 })} ${units[exponent]}`;
}

/** An API timestamp as an instant; the ones without an offset are UTC. */
export function instant(value: string): Date {
  return parseApiInstant(value) ?? new Date(value);
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return uiText("Never");
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(instant(value));
}

export function formatDateTime(value: string): string {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(instant(value));
}

/** How long ago something happened, or its date once that is more useful. */
export function formatAgo(value: string): string {
  return timeAgo(instant(value).toISOString());
}

/** When a browser last saved or looked something up here. */
export function browserLastUsed(lastUsedAt: string | null): string {
  return lastUsedAt
    ? uiText("Last used {value1}", { value1: formatAgo(lastUsedAt) })
    : uiText("Not used yet");
}
