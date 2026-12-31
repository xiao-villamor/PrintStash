import { ChevronLeft, ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { dayKey, firstWeekday, monthGrid } from "@/lib/calendar-days";
import { cn } from "@/lib/utils";

/** A whole period, shared by Statistics and the cost report's separate range picker. */
export function RangePreset({
  selected,
  onSelect,
  children,
}: {
  selected: boolean;
  onSelect: () => void;
  children: ReactNode;
}) {
  return (
    <li className="min-w-0 only:col-span-full">
      <button
        type="button"
        aria-pressed={selected}
        onClick={onSelect}
        className={cn(
          "h-full w-full rounded-md px-2.5 py-1.5 text-left text-sm wrap-anywhere transition-[color,background-color] duration-press focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:min-h-11",
          selected
            ? "bg-accent text-accent-foreground"
            : "text-muted-foreground hover:bg-muted hover:text-foreground",
        )}
      >
        {children}
      </button>
    </li>
  );
}

function Month({
  month,
  locale,
  start,
  through,
  today,
  onPick,
}: {
  month: Date;
  locale: string;
  start: string;
  through: string | null;
  today: string;
  onPick: (day: string) => void;
}) {
  const firstDay = firstWeekday(locale);
  const weekday = new Intl.DateTimeFormat(locale, { weekday: "narrow" });
  const full = new Intl.DateTimeFormat(locale, { dateStyle: "full" });
  // 2023-01-01 was a Sunday; step from it to name the columns.
  const names = Array.from({ length: 7 }, (_, index) =>
    weekday.format(new Date(2023, 0, 1 + ((index + firstDay) % 7))),
  );
  const title = new Intl.DateTimeFormat(locale, { month: "long", year: "numeric" }).format(month);
  return (
    <table
      className="border-separate border-spacing-x-0 border-spacing-y-0.5 text-sm"
      aria-label={title}
    >
      <caption className="pb-2 text-sm font-medium">{title}</caption>
      <thead>
        <tr>
          {names.map((name, index) => (
            <th
              // Narrow names repeat (T, T); the weekday number is the identity.
              key={(index + firstDay) % 7}
              scope="col"
              className="size-8 text-xs font-normal text-muted-foreground"
            >
              {name}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {monthGrid(month, firstDay).map((week) => (
          <tr key={week.find(Boolean)?.toISOString()}>
            {week.map((date, index) => {
              if (!date) return <td key={`pad-${index}`} className="size-8" />;
              const key = dayKey(date);
              const end = through ?? start;
              const edge = key === start || key === through;
              const selected = key >= start && key <= end;
              const future = key > today;
              return (
                <td
                  key={key}
                  className={cn(
                    "p-0",
                    selected && "bg-accent text-accent-foreground",
                    selected && (key === start || !week[index - 1]) && "rounded-s-md",
                    selected && (key === end || !week[index + 1]) && "rounded-e-md",
                  )}
                >
                  <button
                    type="button"
                    disabled={future}
                    aria-pressed={selected}
                    aria-label={full.format(date)}
                    onClick={() => onPick(key)}
                    className={cn(
                      "relative grid h-8 w-full min-w-8 place-items-center font-mono text-xs tabular-nums transition-[color,background-color] duration-press focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:text-muted-foreground/40 pointer-coarse:h-11",
                      edge
                        ? "rounded-md bg-foreground font-semibold text-background"
                        : selected
                          ? "hover:underline"
                          : "rounded-md hover:bg-muted",
                      key === today && !edge && "font-semibold underline underline-offset-4",
                    )}
                  >
                    {date.getDate()}
                  </button>
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/**
 * Two months side by side for picking a range of past days: the month of
 * `anchor` and the one before, stepped with the arrows beside `status`.
 * Days after `today` cannot be picked.
 */
export function RangeCalendar({
  locale,
  anchor,
  onAnchorChange,
  start,
  through,
  today,
  onPick,
  status,
  previousLabel,
  nextLabel,
}: {
  locale: string;
  /** Any day of the later month shown. */
  anchor: Date;
  onAnchorChange: (anchor: Date) => void;
  start: string;
  through: string | null;
  today: string;
  onPick: (day: string) => void;
  /** What the pick so far reads as, announced as it changes. */
  status: ReactNode;
  previousLabel: string;
  nextLabel: string;
}) {
  const previous = new Date(anchor.getFullYear(), anchor.getMonth() - 1, 1);
  const next = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 1);
  return (
    <div className="grid gap-3">
      <div className="flex items-center justify-between gap-3">
        <Button
          size="icon-sm"
          variant="ghost"
          type="button"
          aria-label={previousLabel}
          className="pointer-coarse:size-11"
          onClick={() => onAnchorChange(previous)}
        >
          <ChevronLeft className="size-4" aria-hidden />
        </Button>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {status}
        </p>
        <Button
          size="icon-sm"
          variant="ghost"
          type="button"
          aria-label={nextLabel}
          className="pointer-coarse:size-11"
          disabled={dayKey(next) > today}
          onClick={() => onAnchorChange(next)}
        >
          <ChevronRight className="size-4" aria-hidden />
        </Button>
      </div>
      <div className="grid items-start gap-6 sm:grid-cols-2">
        {[previous, anchor].map((month) => (
          <Month
            key={dayKey(month)}
            month={month}
            locale={locale}
            start={start}
            through={through}
            today={today}
            onPick={onPick}
          />
        ))}
      </div>
    </div>
  );
}
