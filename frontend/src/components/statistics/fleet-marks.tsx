import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useRef, useState } from "react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { IntervalDetails } from "./interval-details";
import { dayLabel } from "./chart-format";
import { dayCounts, daysPerMark } from "@/components/statistics/day-marks";
import { useGrowth } from "@/components/statistics/use-rank-motion";
import { OUTCOME_STYLE } from "@/lib/chart-style";
import { currentLocale, uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

function DeviationBar({ fraction, better }: { fraction: number; better: boolean }) {
  const bar = useRef<HTMLSpanElement>(null);
  const entrance = useChartEntrance("chart-grow");
  const length = Math.max(fraction * 50, 1);
  useGrowth(bar, length);
  return (
    <span
      ref={bar}
      className={cn(
        "absolute inset-y-0",
        better
          ? "start-1/2 origin-left rounded-e-full bg-chart-1 rtl:origin-right"
          : "end-1/2 origin-right rounded-s-full bg-chart-5 rtl:origin-left",
        entrance.className,
      )}
      onAnimationEnd={entrance.onAnimationEnd}
      style={{ width: `${length}%` }}
    />
  );
}

/**
 * How far one rate sits from the fleet's, drawn out from a centre rule that is
 * the fleet: right in blue when the printer does better, left in rose when it
 * does worse. `span` is the difference that reaches the edge, shared by every
 * row so the bars compare.
 */
export function FleetDeviation({ delta, span }: { delta: number | null; span: number }) {
  const fraction = delta === null || span <= 0 ? 0 : Math.min(1, Math.abs(delta) / span);
  return (
    <span aria-hidden className="relative block h-2 rounded-full bg-muted">
      {delta !== null && fraction > 0 && (
        <DeviationBar key={String(delta > 0)} fraction={fraction} better={delta > 0} />
      )}
      <span className="absolute -inset-y-1 start-1/2 w-px bg-foreground/60" />
    </span>
  );
}

type Day = "none" | "clean" | "failed";

/** The days a cell stands for: nothing printed, only successes, or at least one failure. */
function dayState(values: readonly (number | null)[]): Day {
  const { printed, failed } = dayCounts(values);
  if (printed === 0) return "none";
  return failed > 0 ? "failed" : "clean";
}

const DAY_FILL = {
  none: "bg-muted",
  clean: "bg-chart-1-soft",
  failed: OUTCOME_STYLE.failed.swatch,
} as const;

function describeDay(state: Day, date: string) {
  return uiText(
    state === "none" ? "stats.dayNone" : state === "failed" ? "stats.dayFailed" : "stats.dayClean",
    { date },
  );
}

/**
 * The window as a strip of days, so a failure reads as a mark on the day it
 * happened rather than as a dip in a noisy daily rate. Long windows fold
 * consecutive days into one cell, which turns rose when any of them failed;
 * the written count still counts real days, so folding never changes it.
 */
export function DayStrip({
  values,
  days,
  name,
}: {
  /** Daily success rate on days with a finished print; null where nothing finished. */
  values: readonly (number | null)[];
  /** The window's days as ISO dates, one per value. */
  days: readonly string[];
  name: string;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [day, setDay] = useState<string | null>(null);
  const selected = day === null ? -1 : days.indexOf(day);
  const size = daysPerMark(values.length);
  const cells = [];
  for (let start = 0; start < values.length; start += size) {
    const slice = values.slice(start, start + size);
    const state = dayState(slice);
    const first = days[start];
    const last = days[start + slice.length - 1];
    if (!first || !last) continue;
    const when =
      first === last
        ? dayLabel(first, "short")
        : `${dayLabel(first, "short")} – ${dayLabel(last, "short")}`;
    // A folded mark opens on a failed day if possible. The reader can then
    // step through the actual dates, not just the boundaries of that mark.
    const failure = slice.findIndex((rate) => rate !== null && rate < 1);
    const landing = days[start + Math.max(0, failure)];
    cells.push({
      first,
      state,
      landing,
      title: describeDay(state, when),
      active: selected >= start && selected < start + slice.length,
    });
  }
  const { printed, failed } = dayCounts(values);
  const open = selected >= 0;
  const initial = cells.find((cell) => cell.state === "failed")?.landing ?? days[0];
  return (
    <DropdownMenu
      portal
      animate={false}
      role="dialog"
      aria-label={uiText("stats.failureDays")}
      open={open}
      onOpenChange={(show) => setDay(show ? (initial ?? null) : null)}
      className="block min-w-0"
      contentClassName="w-72 border border-border bg-popover p-2 text-sm text-popover-foreground shadow-md"
      trigger={
        <button
          type="button"
          ref={trigger}
          data-menu-trigger
          aria-label={uiText("stats.dayStripOf", { name, failed, printed })}
          aria-haspopup="dialog"
          aria-expanded={open}
          disabled={!initial}
          className="flex min-h-11 w-full items-center gap-3 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={(event) => {
            const mark =
              event.target instanceof Element
                ? event.target.closest<HTMLElement>("[data-day]")?.dataset.day
                : undefined;
            const day = mark ?? initial;
            event.currentTarget.focus({ preventScroll: true });
            setDay((current) =>
              current !== null && (!mark || current === day) ? null : (day ?? null),
            );
          }}
        >
          <span aria-hidden className="flex min-w-0 flex-1 items-stretch gap-px">
            {cells.map((cell) => (
              <span
                key={cell.first}
                data-day={cell.landing}
                title={cell.title}
                className="flex h-11 min-w-0.5 flex-1 items-center"
              >
                <span
                  className={cn(
                    "block h-4 w-full rounded-xs",
                    DAY_FILL[cell.state],
                    cell.active && "ring-2 ring-ring",
                  )}
                />
              </span>
            ))}
          </span>
          <span aria-hidden className="shrink-0 text-xs text-muted-foreground tabular-nums">
            {uiText("stats.dayStripCount", { failed, printed })}
          </span>
        </button>
      }
    >
      {open && day && (
        <IntervalDetails
          name={name}
          index={selected}
          count={days.length}
          description={describeDay(
            dayState(values.slice(selected, selected + 1)),
            new Date(`${day}T00:00:00`).toLocaleDateString(currentLocale(), {
              dateStyle: "medium",
            }),
          )}
          onClose={() => {
            trigger.current?.focus({ preventScroll: true });
            setDay(null);
          }}
          onStep={(offset) => setDay(days[selected + offset] ?? null)}
        />
      )}
    </DropdownMenu>
  );
}
