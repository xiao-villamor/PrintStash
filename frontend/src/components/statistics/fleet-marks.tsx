import { dayCounts, daysPerMark } from "@/components/statistics/day-marks";
import { OUTCOME_STYLE } from "@/lib/chart-style";
import { currentLocale, uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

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
        <span
          className={cn(
            "absolute inset-y-0",
            delta > 0 ? "start-1/2 rounded-e-full bg-chart-1" : "end-1/2 rounded-s-full bg-chart-5",
          )}
          style={{ width: `${Math.max(fraction * 50, 1)}%` }}
        />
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
  const size = daysPerMark(values.length);
  const cells: { key: string; state: Day; title: string }[] = [];
  const format = (day: string | undefined) =>
    day
      ? new Date(`${day}T00:00:00`).toLocaleDateString(currentLocale(), {
          month: "short",
          day: "numeric",
        })
      : "";
  for (let start = 0; start < values.length; start += size) {
    const slice = values.slice(start, start + size);
    const state = dayState(slice);
    const first = format(days[start]);
    const last = format(days[Math.min(start + size, values.length) - 1]);
    const when = size > 1 && first !== last ? `${first} – ${last}` : first;
    cells.push({
      key: String(start),
      state,
      title: uiText(
        state === "none"
          ? "stats.dayNone"
          : state === "failed"
            ? "stats.dayFailed"
            : "stats.dayClean",
        { date: when },
      ),
    });
  }
  const { printed, failed } = dayCounts(values);
  return (
    <span className="flex items-center gap-3">
      <span
        role="img"
        aria-label={uiText("stats.dayStripOf", { name, failed, printed })}
        className="flex h-4 min-w-0 flex-1 items-stretch gap-px"
      >
        {cells.map((cell) => (
          <span
            key={cell.key}
            title={cell.title}
            className={cn("min-w-0.5 flex-1 rounded-xs", DAY_FILL[cell.state])}
          />
        ))}
      </span>
      <span aria-hidden className="shrink-0 text-xs text-muted-foreground tabular-nums">
        {uiText("stats.dayStripCount", { failed, printed })}
      </span>
    </span>
  );
}
