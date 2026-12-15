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
            delta > 0
              ? "start-1/2 rounded-e-full bg-chart-blue"
              : "end-1/2 rounded-s-full bg-chart-rose",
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
  const printed = values.filter((value): value is number => value !== null);
  if (printed.length === 0) return "none";
  return printed.some((value) => value < 1) ? "failed" : "clean";
}

const DAY_FILL = {
  none: "bg-muted",
  clean: "bg-chart-blue-soft",
  failed: "bg-chart-rose",
} as const;

const MAX_CELLS = 31;

/**
 * The window as a strip of days, so a failure reads as a mark on the day it
 * happened rather than as a dip in a noisy daily rate. Long windows fold
 * consecutive days into one cell, which turns rose when any of them failed.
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
  const size = Math.max(1, Math.ceil(values.length / MAX_CELLS));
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
  const printed = cells.filter((cell) => cell.state !== "none").length;
  const failed = cells.filter((cell) => cell.state === "failed").length;
  return (
    <span
      role="img"
      aria-label={uiText("stats.dayStripOf", { name, failed, printed })}
      className="flex h-4 items-stretch gap-px"
    >
      {cells.map((cell) => (
        <span
          key={cell.key}
          title={cell.title}
          className={cn("min-w-0.5 flex-1 rounded-xs", DAY_FILL[cell.state])}
        />
      ))}
    </span>
  );
}
