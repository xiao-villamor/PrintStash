import { formatNumber, parseApiInstant } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import type { CareInterval, MaintenanceCare, MaintenanceLog, PrinterCares } from "@/types";

export const CARES = [
  "lubrication",
  "belts",
  "nozzle",
] as const satisfies readonly MaintenanceCare[];

function knownCare(category: string): MaintenanceCare | undefined {
  const name = category.trim().toLowerCase();
  return CARES.find((care) => care === name);
}

/** The name of a kind of care, or what someone wrote for anything else. */
export function careLabel(category: string): string {
  const care = knownCare(category);
  return care ? uiText(`care.${care}`) : category;
}

export interface CareStatus {
  care: MaintenanceCare;
  interval: number;
  /** Null while nobody has recorded this care, so nothing says when it is due. */
  progress: { lastDoneAt: string; hoursLeft: number; share: number } | null;
}

export function careStatuses(
  intervals: readonly CareInterval[],
  printer: PrinterCares | undefined,
): CareStatus[] {
  return intervals.map(({ care, print_hours: interval }) => {
    const done = printer?.cares.find((entry) => entry.care === care);
    return {
      care,
      interval,
      progress: done
        ? {
            lastDoneAt: done.last_done_at,
            hoursLeft: interval - done.print_hours_since,
            share: done.print_hours_since / interval,
          }
        : null,
    };
  });
}

/** How close a printer is to its most pressing care; 1 and above is overdue. */
export function careNeed(statuses: readonly CareStatus[]): number {
  return Math.max(-1, ...statuses.map((status) => status.progress?.share ?? -1));
}

export function dueCares(statuses: readonly CareStatus[]): MaintenanceCare[] {
  return statuses.filter((status) => (status.progress?.share ?? 0) >= 1).map(({ care }) => care);
}

export function hoursLeftText(hoursLeft: number): string {
  if (hoursLeft > 0) return uiText("care.inHours", { hours: formatNumber(Math.ceil(hoursLeft)) });
  const overdue = Math.floor(-hoursLeft);
  return overdue === 0
    ? uiText("care.dueNow")
    : uiText("care.overdue", { hours: formatNumber(overdue) });
}

function dateFormat(options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat(currentLocale(), options);
}

/** "Oct 24", with the year once it is not this one. */
export function shortDate(instant: string): string {
  const date = parseApiInstant(instant);
  if (date === null) return uiText("Not recorded");
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return dateFormat({ month: "short", day: "numeric", year }).format(date);
}

export function dateTile(instant: string): { month: string; day: string } | null {
  const date = parseApiInstant(instant);
  if (date === null) return null;
  return {
    month: dateFormat({ month: "short" }).format(date),
    day: dateFormat({ day: "numeric" }).format(date),
  };
}

function calendarDaysUntil(date: Date): number {
  const midnight = (value: Date) =>
    Date.UTC(value.getFullYear(), value.getMonth(), value.getDate()) / 86_400_000;
  return midnight(date) - midnight(new Date());
}

function dayName(date: Date): string {
  const days = calendarDaysUntil(date);
  if (days !== 0 && days !== 1)
    return dateFormat({ weekday: "short", month: "short", day: "numeric" }).format(date);
  const name = new Intl.RelativeTimeFormat(currentLocale(), { numeric: "auto" }).format(
    days,
    "day",
  );
  return name.charAt(0).toLocaleUpperCase(currentLocale()) + name.slice(1);
}

/** "Tomorrow, 1:46 – 4:46 PM", or until when one that has begun lasts. */
export function plannedTime(startsAt: string, endsAt: string): string {
  const start = parseApiInstant(startsAt);
  const end = parseApiInstant(endsAt);
  if (start === null || end === null) return uiText("Not recorded");
  const time = { hour: "numeric", minute: "2-digit" } as const;
  const instant = { month: "short", day: "numeric", ...time } as const;
  if (start.getTime() <= Date.now()) {
    const until = dateFormat(calendarDaysUntil(end) === 0 ? time : instant).format(end);
    return uiText("care.nowUntil", { time: until });
  }
  if (start.toDateString() === end.toDateString())
    return `${dayName(start)}, ${dateFormat(time).formatRange(start, end)}`;
  return dateFormat(instant).formatRange(start, end);
}

interface Visit {
  id: number;
  printerId: number;
  performedAt: string;
  done: string[];
  notes: string[];
}

/** Records of one printer made at the same moment are one visit. */
export function visits(records: readonly MaintenanceLog[]): Visit[] {
  const found: Visit[] = [];
  for (const record of records) {
    const last = found.at(-1);
    const label = careLabel(record.category);
    if (last?.printerId === record.printer_id && last.performedAt === record.performed_at) {
      last.done.push(label);
      if (record.note && !last.notes.includes(record.note)) last.notes.push(record.note);
      continue;
    }
    found.push({
      id: record.id,
      printerId: record.printer_id,
      performedAt: record.performed_at,
      done: [label],
      notes: record.note ? [record.note] : [],
    });
  }
  return found;
}
