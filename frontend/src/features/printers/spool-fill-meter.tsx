import { formatPercent } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { isLowSpool } from "@/features/printers/spool-display";

/** A filament gauge. The visible text beside it carries the exact amount. */
export function SpoolFillMeter({ percent, className }: { percent: number; className?: string }) {
  const value = Math.max(0, Math.min(100, percent));
  const rounded = Math.round(value);
  return (
    <div
      role="meter"
      aria-label={uiText("Filament left")}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={rounded}
      aria-valuetext={formatPercent(rounded)}
      className={`h-1.5 overflow-hidden rounded-full bg-muted ${className ?? ""}`}
    >
      <div
        className={`h-full origin-left rounded-full ${isLowSpool(value) ? "bg-warning" : "bg-chart-blue"}`}
        style={{ transform: `scaleX(${value / 100})` }}
      />
    </div>
  );
}
