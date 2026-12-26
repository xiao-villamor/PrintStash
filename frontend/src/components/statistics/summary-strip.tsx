import { Figure } from "@/components/statistics/figure";
import { uiText } from "@/lib/locale";
import type { Better } from "@/lib/statistics-readings";
import { cn } from "@/lib/utils";
import type { Change } from "@/lib/statistics-overview";

export interface SummaryItem {
  label: string;
  note?: string;
  /** The formatted reading, or null when nothing was measured. */
  value: string | null;
  change: Change | null;
  better: Better;
  /** The period bucket by bucket, drawn as a sparkline under the figure. */
  series?: readonly (number | null)[];
  seriesMax?: number;
}

/** The period's headline figures in one joined strip, each against the period before. */
export function SummaryStrip({
  items,
  columns,
  framed = true,
  fill = false,
}: {
  items: SummaryItem[];
  /** Inside a panel the strip is the panel's body, with no frame of its own. */
  framed?: boolean;
  /** Share the box's whole height between the rows, so the joined cells reach its edge. */
  fill?: boolean;
  /** A fixed column count, for a strip that never grows, such as a preview. */
  columns?: 2;
}) {
  return (
    // The strip lays out by its own width, so a narrow panel or a preview stays readable.
    <div className={cn("@container", fill && "h-full")}>
      <section
        aria-label={uiText("stats.periodSummary")}
        className={cn(
          "grid grid-cols-2 overflow-hidden",
          fill && "h-full auto-rows-[minmax(min-content,1fr)] overflow-y-auto",
          framed && "rounded-lg border bg-card",
          !columns && items.length === 4 && "@min-[42rem]:grid-cols-4",
          !columns && items.length === 5 && "@min-[52rem]:grid-cols-5",
          !columns && items.length === 6 && "@xl:grid-cols-3 @5xl:grid-cols-6",
        )}
      >
        {items.map((item) => (
          <Figure
            key={item.label}
            label={item.label}
            note={item.note}
            wrapLabel={!columns}
            shown={item.value}
            change={item.change}
            better={item.better}
            series={item.series}
            seriesMax={item.seriesMax}
            fitSparkline={fill}
            size="md"
            // A filled strip is a panel's body, so its cells keep the panel's inset
            // and line up with its title; a fixed preview packs tighter.
            className={cn(
              "-ms-px -mt-px border-s border-t p-4",
              columns && !fill && "px-3 py-3",
              !columns && "@max-[22rem]:px-2.5",
              !columns && items.length === 5 && "@max-[52rem]:last:col-span-2",
              fill && !columns && "@5xl:py-1.5",
            )}
          />
        ))}
      </section>
    </div>
  );
}
