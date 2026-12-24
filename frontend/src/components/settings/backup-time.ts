import { currentLocale } from "@/lib/locale";

/**
 * The daily backup runs at a fixed UTC time, and a person sets it on their own clock.
 * Both directions use today's offset, so the shown time moves when the clocks change
 * and the time on the server does not.
 */
const CLOCK = /^(\d{2}):(\d{2})$/;

function shift(time: string, minutes: number): string {
  const match = CLOCK.exec(time);
  if (!match) return "";
  const total = (Number(match[1]) * 60 + Number(match[2]) + minutes + 2 * 1440) % 1440;
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

export function utcToLocalTime(time: string, offset = new Date().getTimezoneOffset()): string {
  return shift(time, -offset);
}

export function localToUtcTime(time: string, offset = new Date().getTimezoneOffset()): string {
  return shift(time, offset);
}

/** The same UTC time as people here write it, such as `6:00 PM`. */
export function formatUtcTime(time: string, now = new Date()): string {
  const [hours = 0, minutes = 0] = time.split(":").map(Number);
  const at = new Date(now);
  at.setUTCHours(hours, minutes, 0, 0);
  return new Intl.DateTimeFormat(currentLocale(), { timeStyle: "short" }).format(at);
}

/** The city this browser keeps time by, such as `Madrid` for `Europe/Madrid`. */
export function localTimeZoneName(
  zone = new Intl.DateTimeFormat().resolvedOptions().timeZone,
): string {
  return (zone.split("/").at(-1) ?? zone).replaceAll("_", " ");
}
