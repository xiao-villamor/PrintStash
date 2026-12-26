import { ArrowDownRight, ArrowRight, ArrowUpRight } from "lucide-react";
import type { ReactNode } from "react";

import { Sparkline } from "@/components/statistics/sparkline";
import { uiText } from "@/lib/locale";
import type { Change } from "@/lib/statistics-overview";
import { changeText, changeVerdict, splitUnit, type Better } from "@/lib/statistics-readings";
import { cn } from "@/lib/utils";

const TONE = {
  good: "bg-success/10 text-success",
  bad: "bg-destructive/10 text-destructive",
  neutral: "bg-muted text-muted-foreground",
} as const;

const ARROW = { up: ArrowUpRight, down: ArrowDownRight, flat: ArrowRight } as const;

/**
 * A change against the previous period as a small tinted chip: green when it
 * is good news, red when it is bad, grey when the direction means nothing.
 */
export function ChangeChip({ change, better }: { change: Change; better: Better }) {
  const Arrow = ARROW[change.trend];
  return (
    <span
      title={uiText("dashboards.vsPrevious")}
      // `relative` holds the screen-reader text inside the chip: an absolutely
      // placed span with no positioned ancestor would stretch the page itself.
      className={cn(
        "relative inline-flex items-center gap-0.5 rounded px-1 py-px font-mono text-xs whitespace-nowrap tabular-nums",
        TONE[changeVerdict(change, better)],
      )}
    >
      <Arrow aria-hidden className="size-3" />
      {changeText(change)}
      <span className="sr-only"> {uiText("dashboards.vsPrevious")}</span>
    </span>
  );
}

/**
 * A headline reading is set in Inter with proportional figures, which read
 * evenly at display sizes; a compact reading in a list or a column stays in
 * mono with tabular figures, so a column of them lines up.
 */
const READING_SIZE = {
  lg: { number: "font-sans text-3xl tracking-tight", unit: "text-base" },
  md: { number: "font-sans text-2xl tracking-tight", unit: "text-sm" },
  sm: { number: "font-mono text-sm tabular-nums", unit: "text-xs" },
} as const;

/** A reading with its unit drawn smaller and quieter than the number. */
export function Reading({ shown, size }: { shown: string; size: keyof typeof READING_SIZE }) {
  const { number, space, unit } = splitUnit(shown);
  return (
    <span className={cn("font-semibold", READING_SIZE[size].number)}>
      {number}
      {space}
      {unit && (
        <span className={cn("font-medium text-muted-foreground", READING_SIZE[size].unit)}>
          {unit}
        </span>
      )}
    </span>
  );
}

/**
 * One figure for the period: the number with its unit, the change against the
 * period before, an optional line under it and an optional sparkline of the
 * period, so every headline number reads alike on every Statistics screen.
 */
export function Figure({
  label,
  wrapLabel = false,
  shown,
  change,
  better = "neither",
  note,
  series,
  seriesMax,
  fitSparkline = false,
  trend,
  before,
  size = "lg",
  className,
}: {
  label?: string;
  wrapLabel?: boolean;
  /** The formatted reading, or null when nothing was measured. */
  shown: string | null;
  change?: Change | null;
  better?: Better;
  /** A quieter line, such as what the number covers or why it is missing. */
  note?: ReactNode;
  /** The period bucket by bucket; a null bucket is a gap, not a zero. */
  series?: readonly (number | null)[];
  seriesMax?: number;
  fitSparkline?: boolean;
  /** The period bucket by bucket as a chart with its own scale, in place of the sparkline. */
  trend?: ReactNode;
  /** The reading the period before, set beside the change it is measured from. */
  before?: string | null;
  size?: keyof typeof READING_SIZE;
  className?: string;
}) {
  const values = series?.filter((value): value is number => value !== null) ?? [];
  return (
    <div className={cn("flex min-w-0 flex-col gap-1.5", className)}>
      {label && (
        <div
          className={cn("text-sm text-muted-foreground", wrapLabel ? "wrap-anywhere" : "truncate")}
          title={label}
        >
          {label}
        </div>
      )}
      {/* The change always sits on its own line under the number, so a row of
          figures keeps its numbers and chips aligned however wide it is. */}
      <div
        className={
          wrapLabel
            ? "text-balance wrap-anywhere @max-[22rem]:[&>span]:text-xl"
            : "whitespace-nowrap"
        }
      >
        {shown === null ? (
          <span className={cn("font-semibold text-muted-foreground", READING_SIZE[size].number)}>
            —
          </span>
        ) : (
          <Reading shown={shown} size={size} />
        )}
      </div>
      {(change || note) && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
          {change && <ChangeChip change={change} better={better} />}
          {change && before && <span>{uiText("stats.fromBefore", { value: before })}</span>}
          {note}
        </div>
      )}
      {trend ? (
        <div className="flex min-h-0 flex-1 flex-col pt-3">{trend}</div>
      ) : (
        series &&
        values.length > 1 && (
          <Sparkline
            values={series}
            max={seriesMax ?? Math.max(...values)}
            label={uiText("stats.periodShape")}
            className={cn(
              "mt-auto",
              size === "lg" ? "h-14" : "h-12",
              fitSparkline && "h-auto min-h-6 max-h-12 flex-1",
            )}
          />
        )
      )}
    </div>
  );
}
