import { NextFreePrinter } from "@/features/printers/observed";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { FleetSummary } from "@/types";

type HealthFilter = "ready" | "attention";

const FLEET_METRIC_COLORS = {
  ready: "text-success",
  active: "text-primary",
  queued: "text-foreground",
  attention: "text-warning",
};

function FleetMetric({
  label,
  tone,
  value,
  onClick,
  selected,
}: {
  label: string;
  tone: keyof typeof FLEET_METRIC_COLORS;
  value: number | undefined;
  onClick?: () => void;
  selected?: boolean;
}) {
  const contents = (
    <>
      <span
        className={`font-mono text-xl font-semibold leading-none tabular-nums ${value ? FLEET_METRIC_COLORS[tone] : "text-muted-foreground"}`}
      >
        {value === undefined ? "—" : formatNumber(value)}
      </span>
      <span className="text-xs text-muted-foreground">{label}</span>
    </>
  );
  const classes = "flex min-w-26 flex-col items-start gap-0.5 px-4 py-2.5 text-left";
  return onClick ? (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onClick}
      className={`${classes} ${selected ? "bg-accent text-accent-foreground" : "bg-card text-card-foreground"} hover:bg-muted hover:text-foreground focus-visible:z-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring transition-transform duration-press active:scale-[0.98] motion-reduce:transition-none`}
    >
      {contents}
    </button>
  ) : (
    <div className={`${classes} bg-card text-card-foreground`}>{contents}</div>
  );
}

/** How the fleet stands now, and which printer frees up first while none is ready. */
export function FleetMetrics({
  readyCount,
  attentionCount,
  summary,
  healthFilter,
  onHealthFilter,
  openQueue,
}: {
  readyCount: number;
  attentionCount: number;
  summary: FleetSummary | undefined;
  healthFilter: HealthFilter | null;
  onHealthFilter: (filter: HealthFilter | null) => void;
  openQueue?: (filter: "active" | "queued") => void;
}) {
  const toggle = (filter: HealthFilter) => () =>
    onHealthFilter(healthFilter === filter ? null : filter);
  return (
    <div className="grid min-w-0 gap-2 @max-md/fleet:w-full">
      <div className="grid w-full grid-cols-2 overflow-hidden rounded-lg border border-border bg-card @md/fleet:flex @md/fleet:w-auto @md/fleet:justify-self-start [&>*]:border-border @max-md/fleet:[&>*:nth-child(even)]:border-l @max-md/fleet:[&>*:nth-child(n+3)]:border-t @md/fleet:[&>*:not(:first-child)]:border-l">
        <FleetMetric
          label={uiText("Ready")}
          tone="ready"
          value={readyCount}
          selected={healthFilter === "ready"}
          onClick={toggle("ready")}
        />
        <FleetMetric
          label={uiText("Active jobs")}
          tone="active"
          value={summary?.active_jobs}
          onClick={openQueue && (() => openQueue("active"))}
        />
        <FleetMetric
          label={uiText("Queued jobs")}
          tone="queued"
          value={summary?.queued_jobs}
          onClick={openQueue && (() => openQueue("queued"))}
        />
        <FleetMetric
          label={uiText("Needs attention")}
          tone="attention"
          value={attentionCount}
          selected={healthFilter === "attention"}
          onClick={toggle("attention")}
        />
      </div>
      <NextFreePrinter rows={summary?.printers ?? []} />
    </div>
  );
}
