import { barFraction } from "@/lib/statistics-readings";
import { cn } from "@/lib/utils";

/**
 * A meter for a fraction of the row it sits in, on a track in a light step of
 * its own colour. It grows from the start edge by scaling, so a changing
 * reading never reflows the row; a measured sliver keeps a visible minimum.
 */
export function MeasureBar({
  fraction,
  muted = false,
  className,
}: {
  fraction: number | null;
  /** A row whose name is unknown draws in the quiet neutral. */
  muted?: boolean;
  className?: string;
}) {
  return (
    <span
      aria-hidden
      className={cn(
        "block h-2 overflow-hidden rounded-full",
        muted ? "bg-muted" : "bg-chart-blue-soft",
        className,
      )}
    >
      <span
        className={cn(
          "block h-full origin-left rounded-full rtl:origin-right",
          muted ? "bg-muted-foreground/50" : "bg-chart-blue",
        )}
        style={{ transform: `scaleX(${barFraction(fraction)})` }}
      />
    </span>
  );
}
