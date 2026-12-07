import type { Change } from "@/lib/statistics-overview";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

export interface SummaryItem {
  label: string;
  value: string;
  change: Change | null;
  /** Whether a rise is good news (success rate) or bad news (cost). */
  better: "up" | "down" | "neither";
}

function changeText(change: Change) {
  const sign = change.amount > 0 ? "+" : change.amount < 0 ? "−" : "";
  const amount = formatNumber(Math.abs(change.amount), { maximumFractionDigits: 1 });
  return change.unit === "points" ? `${sign}${amount} pp` : `${sign}${amount}%`;
}

function changeTone(change: Change, better: SummaryItem["better"]) {
  if (change.trend === "flat" || better === "neither") return "text-muted-foreground";
  return change.trend === better ? "text-success" : "text-destructive";
}

/** The period's headline numbers in one joined strip, each against the period before. */
export function SummaryStrip({ items }: { items: SummaryItem[] }) {
  return (
    <section
      aria-label={uiText("stats.periodSummary")}
      className="flex flex-wrap rounded-lg border bg-card"
    >
      {items.map((item) => (
        <div key={item.label} className="min-w-36 flex-1 border-l px-4 py-2.5 first:border-l-0">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-lg font-semibold tabular-nums">{item.value}</span>
            {item.change && (
              <span
                className={cn(
                  "font-mono text-xs tabular-nums",
                  changeTone(item.change, item.better),
                )}
              >
                {changeText(item.change)}
              </span>
            )}
          </div>
          <div className="mt-0.5 text-xs text-muted-foreground">{item.label}</div>
        </div>
      ))}
    </section>
  );
}
