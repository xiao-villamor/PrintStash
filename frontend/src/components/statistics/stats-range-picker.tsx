import { CalendarDays, ChevronDown } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { RangeCalendar } from "@/components/ui/range-calendar";
import { dayKey, parseDay, pickRangeDay, type DayRange } from "@/lib/calendar-days";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  STATS_PRESETS,
  statsRangeDays,
  type StatsPreset,
  type StatsRange,
} from "@/lib/stats-range";
import { cn } from "@/lib/utils";

/** Each preset's name and its group: rolling ranges, calendar ones, then everything. */
const PRESETS = {
  "7d": { label: "stats.range.7d", group: "rolling" },
  "30d": { label: "stats.range.30d", group: "rolling" },
  "90d": { label: "stats.range.90d", group: "rolling" },
  "1y": { label: "stats.range.1y", group: "rolling" },
  thisMonth: { label: "stats.range.thisMonth", group: "calendar" },
  lastMonth: { label: "stats.range.lastMonth", group: "calendar" },
  thisQuarter: { label: "stats.range.thisQuarter", group: "calendar" },
  thisYear: { label: "stats.range.thisYear", group: "calendar" },
  all: { label: "stats.range.all", group: "all" },
} as const satisfies Record<StatsPreset, { label: string; group: string }>;

const GROUPS = (["rolling", "calendar", "all"] as const).map((group) =>
  STATS_PRESETS.filter((preset) => PRESETS[preset].group === group),
);

/**
 * The Statistics time range as one control, in the manner of a dashboard
 * time picker: the range and its days on a button, and a panel of quick
 * ranges, which apply at once, beside a two-month calendar for any other
 * span of whole days.
 */
export function StatsRangePicker({
  range,
  onChange,
}: {
  range: StatsRange;
  onChange: (range: StatsRange) => void;
}) {
  const locale = useUiLocale();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<DayRange>({ start: "", through: null });
  const [anchor, setAnchor] = useState(() => new Date());
  const now = new Date();
  const today = dayKey(now);
  const format = new Intl.DateTimeFormat(locale, { dateStyle: "medium" });
  const dates = (start: Date, through: Date) =>
    uiText("stats.range.dates", { start: format.format(start), end: format.format(through) });
  const shown = statsRangeDays(range, now);
  const title = range.kind === "preset" ? uiText(PRESETS[range.preset].label) : null;
  const span = shown && dates(shown.start, shown.through);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  function toggle(next: boolean) {
    if (next) {
      // The calendar opens on the shown days, or on today for all history.
      const days = statsRangeDays(range, new Date());
      setDraft(
        days
          ? { start: dayKey(days.start), through: dayKey(days.through) }
          : { start: today, through: null },
      );
      setAnchor(days?.through ?? new Date());
    }
    setOpen(next);
  }

  function choose(next: StatsRange) {
    onChange(next);
    setOpen(false);
  }

  return (
    <DropdownMenu
      open={open}
      onOpenChange={toggle}
      portal
      role="dialog"
      align="end"
      aria-label={uiText("stats.range.label")}
      contentClassName="w-max max-w-[calc(100vw-2rem)] overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg"
      trigger={
        <Button
          size="sm"
          variant="outline"
          type="button"
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-label={`${uiText("stats.range.label")}: ${[title, span].filter(Boolean).join(", ")}`}
          onClick={() => toggle(!open)}
        >
          <CalendarDays className="size-4" aria-hidden />
          {title && <span className="font-semibold">{title}</span>}
          {span && (
            <span className={cn("tabular-nums", title ? "text-muted-foreground" : "font-semibold")}>
              {span}
            </span>
          )}
          <ChevronDown className="size-4 text-muted-foreground" aria-hidden />
        </Button>
      }
    >
      <div className="grid sm:grid-cols-[11rem_auto]">
        <div className="border-b p-2 sm:border-r sm:border-b-0">
          <p className="px-2.5 pt-1 pb-2 text-xs font-medium text-muted-foreground">
            {uiText("stats.range.quick")}
          </p>
          {GROUPS.map((group) => (
            <ul
              key={group[0]}
              className="grid gap-0.5 border-t border-border/60 py-1 first-of-type:border-t-0 first-of-type:pt-0"
            >
              {group.map((preset) => {
                const active = range.kind === "preset" && range.preset === preset;
                return (
                  <li key={preset}>
                    <button
                      type="button"
                      aria-pressed={active}
                      onClick={() => choose({ kind: "preset", preset })}
                      className={cn(
                        "w-full rounded-md px-2.5 py-1.5 text-left text-sm transition-[color,background-color] duration-press focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        active
                          ? "bg-accent text-accent-foreground"
                          : "text-muted-foreground hover:bg-muted hover:text-foreground",
                      )}
                    >
                      {uiText(PRESETS[preset].label)}
                    </button>
                  </li>
                );
              })}
            </ul>
          ))}
        </div>
        <div className="grid content-start gap-3 p-3">
          <RangeCalendar
            locale={locale}
            anchor={anchor}
            onAnchorChange={setAnchor}
            start={draft.start}
            through={draft.through}
            today={today}
            onPick={(day) => setDraft((current) => pickRangeDay(current, day))}
            previousLabel={uiText("stats.range.previousMonth")}
            nextLabel={uiText("stats.range.nextMonth")}
            status={
              draft.through === null
                ? uiText("stats.range.pickLastDay")
                : dates(parseDay(draft.start), parseDay(draft.through))
            }
          />
          <div className="flex flex-wrap items-center gap-3 border-t pt-3">
            <p className="text-xs text-muted-foreground">
              {uiText("stats.range.zone", { timezone })}
            </p>
            <div className="ms-auto flex gap-2">
              <Button size="sm" variant="ghost" type="button" onClick={() => setOpen(false)}>
                {uiText("Cancel")}
              </Button>
              <Button
                size="sm"
                type="button"
                disabled={draft.through === null}
                onClick={() => {
                  if (draft.through === null) return;
                  choose({ kind: "custom", start: draft.start, through: draft.through });
                }}
              >
                {uiText("Apply")}
              </Button>
            </div>
          </div>
        </div>
      </div>
    </DropdownMenu>
  );
}
