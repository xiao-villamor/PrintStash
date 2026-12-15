import { CalendarDays, ChevronDown, ChevronLeft, ChevronRight } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useUiLocale } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { resolveFilters, type ReportDraft } from "./filters";
import { reportText as t, type ReportMessage } from "./text";

/** A day as the report stores it: the local calendar date, `YYYY-MM-DD`. */
function dayKey(value: Date) {
  const year = String(value.getFullYear()).padStart(4, "0");
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function parseDay(value: string) {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year, month - 1, day);
}

function addDays(value: Date, days: number) {
  const next = new Date(value);
  next.setDate(next.getDate() + days);
  return next;
}

/**
 * Ready-made periods, all within the report's 93-day limit, computed from
 * today in the reader's own calendar.
 */
const PRESETS = [
  {
    key: "presetThisMonth",
    range: (today: Date) => [new Date(today.getFullYear(), today.getMonth(), 1), today],
  },
  {
    key: "presetLastMonth",
    range: (today: Date) => [
      new Date(today.getFullYear(), today.getMonth() - 1, 1),
      new Date(today.getFullYear(), today.getMonth(), 0),
    ],
  },
  { key: "presetLast30", range: (today: Date) => [addDays(today, -29), today] },
  { key: "presetLast90", range: (today: Date) => [addDays(today, -89), today] },
  {
    key: "presetThisQuarter",
    range: (today: Date) => [
      new Date(today.getFullYear(), Math.floor(today.getMonth() / 3) * 3, 1),
      today,
    ],
  },
  {
    key: "presetLastQuarter",
    range: (today: Date) => {
      const first = Math.floor(today.getMonth() / 3) * 3;
      return [new Date(today.getFullYear(), first - 3, 1), new Date(today.getFullYear(), first, 0)];
    },
  },
] as const satisfies readonly {
  key: ReportMessage;
  range: (today: Date) => readonly [Date, Date];
}[];

/** Sunday-first calendars for the locales that read them that way; Monday elsewhere. */
function firstWeekday(locale: string) {
  return /^(en|ja)\b/.test(locale) && locale !== "en-GB" ? 0 : 1;
}

/** One month as rows of weeks, padded with nulls before the first day. */
function monthGrid(month: Date, firstDay: number) {
  const first = new Date(month.getFullYear(), month.getMonth(), 1);
  const length = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
  const lead = (first.getDay() - firstDay + 7) % 7;
  const cells: (Date | null)[] = Array.from({ length: lead }, () => null);
  for (let day = 1; day <= length; day += 1)
    cells.push(new Date(month.getFullYear(), month.getMonth(), day));
  while (cells.length % 7) cells.push(null);
  return Array.from({ length: cells.length / 7 }, (_, row) => cells.slice(row * 7, row * 7 + 7));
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
                      "relative grid h-8 w-full min-w-8 place-items-center font-mono text-xs tabular-nums transition-[color,background-color] duration-press focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:text-muted-foreground/40",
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
 * The report period as one control: the applied range on a button, and a
 * panel with ready-made periods, a two-month range calendar and the
 * currency, applied together so the report reads once per change.
 */
export function PeriodPicker({
  applied,
  timezone,
  open,
  onOpenChange,
  onApply,
}: {
  applied: ReportDraft;
  timezone: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onApply: (draft: ReportDraft) => void;
}) {
  const locale = useUiLocale();
  const errorId = useId();
  const currencyId = useId();
  const today = dayKey(new Date());
  const [start, setStart] = useState(applied.start);
  const [through, setThrough] = useState<string | null>(applied.through);
  const [currency, setCurrency] = useState(applied.currency);
  const [error, setError] = useState<ReportMessage | null>(null);
  const [anchor, setAnchor] = useState(() => parseDay(applied.through));
  const previous = new Date(anchor.getFullYear(), anchor.getMonth() - 1, 1);
  const format = new Intl.DateTimeFormat(locale, { dateStyle: "medium" });
  const label = t("appliedRange", {
    start: format.format(parseDay(applied.start)),
    end: format.format(parseDay(applied.through)),
  });

  function reset() {
    setStart(applied.start);
    setThrough(applied.through);
    setCurrency(applied.currency);
    setError(null);
    setAnchor(parseDay(applied.through));
  }

  function toggle(next: boolean) {
    if (next) reset();
    onOpenChange(next);
  }

  // The first pick starts a new range; the second closes it, in either order.
  function pick(day: string) {
    setError(null);
    if (through !== null) {
      setStart(day);
      setThrough(null);
    } else if (day < start) {
      setThrough(start);
      setStart(day);
    } else setThrough(day);
  }

  function apply() {
    const draft = { start, through: through ?? start, currency };
    const result = resolveFilters(draft, timezone);
    if (result.error) {
      setError(result.error);
      return;
    }
    onApply({ ...draft, currency: currency.trim().toUpperCase() });
    onOpenChange(false);
  }

  const preset = PRESETS.find(({ range }) => {
    const [from, to] = range(parseDay(today));
    return dayKey(from) === start && dayKey(to) === through;
  })?.key;

  return (
    <DropdownMenu
      open={open}
      onOpenChange={toggle}
      role="dialog"
      align="start"
      aria-label={t("periodTitle")}
      contentClassName="w-max max-w-[calc(100vw-2rem)] overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg"
      trigger={
        <Button
          size="sm"
          variant="outline"
          type="button"
          aria-haspopup="dialog"
          aria-expanded={open}
          onClick={() => toggle(!open)}
        >
          <CalendarDays className="size-4" aria-hidden />
          <span className="font-semibold">{label}</span>
          <span className="text-muted-foreground">{applied.currency}</span>
          <ChevronDown className="size-4 text-muted-foreground" aria-hidden />
        </Button>
      }
    >
      <div className="grid sm:grid-cols-[11rem_auto]">
        <ul className="grid content-start gap-0.5 border-b p-2 sm:border-r sm:border-b-0">
          {PRESETS.map(({ key, range }) => (
            <li key={key}>
              <button
                type="button"
                aria-pressed={preset === key}
                onClick={() => {
                  const [from, to] = range(parseDay(today));
                  setStart(dayKey(from));
                  setThrough(dayKey(to));
                  setAnchor(to);
                  setError(null);
                }}
                className={cn(
                  "w-full rounded-md px-2.5 py-1.5 text-left text-sm transition-[color,background-color] duration-press focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  preset === key
                    ? "bg-accent text-accent-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {t(key)}
              </button>
            </li>
          ))}
        </ul>
        <div className="grid gap-3 p-3">
          <div className="flex items-center justify-between">
            <Button
              size="icon-sm"
              variant="ghost"
              type="button"
              aria-label={t("previousMonth")}
              onClick={() => setAnchor(previous)}
            >
              <ChevronLeft className="size-4" aria-hidden />
            </Button>
            <p className="text-sm text-muted-foreground" aria-live="polite">
              {through === null
                ? t("pickLastDay")
                : t("appliedRange", {
                    start: format.format(parseDay(start)),
                    end: format.format(parseDay(through)),
                  })}
            </p>
            <Button
              size="icon-sm"
              variant="ghost"
              type="button"
              aria-label={t("nextMonth")}
              disabled={dayKey(new Date(anchor.getFullYear(), anchor.getMonth() + 1, 1)) > today}
              onClick={() => setAnchor(new Date(anchor.getFullYear(), anchor.getMonth() + 1, 1))}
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
                onPick={pick}
              />
            ))}
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3 border-t p-3">
        <label htmlFor={currencyId} className="text-sm text-muted-foreground">
          {t("currency")}
        </label>
        <Input
          id={currencyId}
          className="h-8 w-20 uppercase"
          maxLength={3}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={error === "invalidCurrency"}
          aria-describedby={error ? errorId : undefined}
          value={currency}
          onChange={(event) => {
            setError(null);
            setCurrency(event.target.value);
          }}
        />
        <p className="text-xs text-muted-foreground">{t("zone", { timezone })}</p>
        <div className="ms-auto flex gap-2">
          <Button size="sm" variant="ghost" type="button" onClick={() => onOpenChange(false)}>
            {t("cancel")}
          </Button>
          <Button size="sm" type="button" disabled={through === null} onClick={apply}>
            {t("apply")}
          </Button>
        </div>
        {error && (
          <p id={errorId} role="alert" className="basis-full text-sm text-destructive">
            {t(error)}
          </p>
        )}
      </div>
    </DropdownMenu>
  );
}
