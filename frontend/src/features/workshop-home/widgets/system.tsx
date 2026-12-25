/**
 * The workshop's surroundings: the time and date where the browser is, and,
 * for administrators, how busy the machine running PrintStash is.
 */
import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ChartFill, ChartTooltipCard, ChartTooltipRow, SeriesKey } from "@/components/ui/chart";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_MARGIN,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { getHostLoad } from "@/lib/api/system";
import { formatBytes, formatDuration, formatNumber, formatPercent } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { HostLoad } from "@/types/system";
import { Panel, ReadError } from "../panel";
import { WidgetLoading } from "./row-link";

/** The current time, renewed each second while the widget is drawn. */
function useNow() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/**
 * The time large, then the date and the time zone. The figures follow the
 * cell's width, so a wider clock reads from across the room.
 */
export function ClockWidget() {
  const { t, locale } = useI18n();
  const now = useNow();
  // The seconds and the day period keep their place in the locale's order, drawn quieter.
  const parts = new Intl.DateTimeFormat(locale, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(now);
  const quiet = new Set(
    parts.flatMap((part, index) =>
      part.type === "second" || part.type === "dayPeriod"
        ? [index, ...(parts[index - 1]?.type === "literal" ? [index - 1] : [])]
        : [],
    ),
  );
  const date = new Intl.DateTimeFormat(locale, {
    weekday: "long",
    month: "long",
    day: "numeric",
  }).format(now);
  const zone = new Intl.DateTimeFormat(locale, { timeZoneName: "long" })
    .formatToParts(now)
    .find((part) => part.type === "timeZoneName")?.value;
  return (
    <section
      aria-label={t("workshop.widget.clock")}
      className="@container/clock flex h-full min-h-0 min-w-0 flex-col items-center justify-center gap-1 overflow-hidden rounded-lg border border-border bg-card px-4 text-center"
    >
      <time
        dateTime={now.toISOString()}
        className="flex items-baseline font-semibold tracking-tight tabular-nums"
      >
        {parts.map((part, index) =>
          quiet.has(index) ? (
            <span
              key={index}
              className="text-base whitespace-pre text-muted-foreground @xs/clock:text-xl"
            >
              {part.value}
            </span>
          ) : (
            <span
              key={index}
              className="text-4xl whitespace-pre @xs/clock:text-5xl @lg/clock:text-6xl"
            >
              {part.value}
            </span>
          ),
        )}
      </time>
      <p className="truncate text-sm font-medium">{date}</p>
      {zone && <p className="truncate text-xs text-muted-foreground">{zone}</p>}
    </section>
  );
}

/** How often the host is read, and the span the trend keeps: five minutes. */
const LOAD_INTERVAL = 3_000;
const LOAD_WINDOW = 5 * 60_000;
const CPU_COLOR = "var(--chart-1)";
const MEMORY_COLOR = "var(--chart-3)";
/** A share above this draws in the warning colour. */
const STRAINED = 0.9;

interface LoadSample {
  at: number;
  /** The one-minute load as a share of the CPUs; above one means work is waiting. */
  cpu: number | null;
  memory: number | null;
}

interface LoadHistory {
  latest: HostLoad;
  samples: LoadSample[];
}

function sample(reading: HostLoad, at: number): LoadSample {
  return {
    at,
    cpu: reading.load ? reading.load.one / reading.cpus : null,
    memory: reading.memory ? reading.memory.used_bytes / reading.memory.total_bytes : null,
  };
}

/**
 * The host's latest reading and the ones before it. The trend lives with the
 * read, so it survives the widget being redrawn and starts again on reload.
 */
function useHostLoad() {
  const client = useQueryClient();
  const key = ["system", "load"];
  return useQuery({
    queryKey: key,
    queryFn: async ({ signal }): Promise<LoadHistory> => {
      const latest = await getHostLoad({ signal });
      const at = Date.now();
      const before = client.getQueryData<LoadHistory>(key)?.samples ?? [];
      return {
        latest,
        samples: [...before, sample(latest, at)].filter((one) => one.at > at - LOAD_WINDOW),
      };
    },
    refetchInterval: LOAD_INTERVAL,
    staleTime: 0,
  });
}

/**
 * The host at a glance: processor load and memory as rings with their
 * figures, then both over the last five minutes, filling the rest of the cell.
 */
export function SystemLoadWidget() {
  const { t } = useI18n();
  const load = useHostLoad();
  const latest = load.data?.latest;
  return (
    <Panel
      title={t("workshop.widget.system_load")}
      status={
        latest?.uptime_seconds != null &&
        t("workshop.uptime", { duration: formatDuration(latest.uptime_seconds) })
      }
    >
      {load.isError && !load.data && (
        <ReadError message={t("workshop.loadUnavailable")} retry={() => void load.refetch()} />
      )}
      {load.isPending && !load.isError && <WidgetLoading />}
      {load.data && latest && (
        <div className="@container/load flex h-full min-h-0 flex-col gap-2 p-3 @min-[72rem]/page:gap-4 @min-[72rem]/page:p-4">
          <div className="grid shrink-0 grid-cols-2 gap-4">
            <LoadGauge
              label={t("workshop.cpuLoad")}
              color={CPU_COLOR}
              share={latest.load ? latest.load.one / latest.cpus : null}
              detail={
                latest.load
                  ? t("workshop.loadAverages", {
                      one: formatNumber(latest.load.one, { maximumFractionDigits: 2 }),
                      five: formatNumber(latest.load.five, { maximumFractionDigits: 2 }),
                      fifteen: formatNumber(latest.load.fifteen, { maximumFractionDigits: 2 }),
                      count: latest.cpus,
                      cpus: formatNumber(latest.cpus),
                    })
                  : null
              }
            />
            <LoadGauge
              label={t("workshop.memory")}
              color={MEMORY_COLOR}
              share={latest.memory ? latest.memory.used_bytes / latest.memory.total_bytes : null}
              detail={
                latest.memory
                  ? t("workshop.memoryUsed", {
                      used: formatBytes(latest.memory.used_bytes),
                      total: formatBytes(latest.memory.total_bytes),
                    })
                  : null
              }
            />
          </div>
          <LoadTrend samples={load.data.samples} />
        </div>
      )}
    </Panel>
  );
}

/** A share as a ring around its percentage, with what it measures beside it. */
function LoadGauge({
  label,
  color,
  share,
  detail,
}: {
  label: string;
  color: string;
  share: number | null;
  detail: string | null;
}) {
  const { t } = useI18n();
  const ring = useChartEntrance("chart-sweep");
  const radius = 26;
  const length = 2 * Math.PI * radius;
  const drawn = share === null ? 0 : Math.min(1, Math.max(0, share));
  const strained = share !== null && share >= STRAINED;
  return (
    <div className="flex min-w-0 flex-col items-center gap-1 @min-[23rem]/load:flex-row @min-[23rem]/load:gap-3">
      <div className="relative grid size-16 shrink-0 place-items-center">
        <svg viewBox="0 0 64 64" aria-hidden className="absolute inset-0 size-full -rotate-90">
          <circle cx={32} cy={32} r={radius} fill="none" className="stroke-muted" strokeWidth={6} />
          {share !== null && (
            <circle
              cx={32}
              cy={32}
              r={radius}
              fill="none"
              stroke={strained ? "var(--warning)" : color}
              strokeWidth={6}
              strokeLinecap="round"
              strokeDasharray={`${drawn * length} ${length}`}
              className={`transition-[stroke-dasharray] duration-slow ease-out motion-reduce:transition-none ${ring.className}`}
              onAnimationEnd={ring.onAnimationEnd}
            />
          )}
        </svg>
        <span className="text-sm font-semibold tabular-nums">
          {share === null ? "—" : formatPercent(Math.round(share * 100))}
        </span>
      </div>
      <div className="grid min-w-0 max-w-full gap-0.5 @max-[23rem]/load:text-center">
        <span className="flex items-center gap-1.5 text-sm font-medium wrap-anywhere @max-[20rem]/load:text-xs @max-[23rem]/load:justify-center">
          <SeriesKey color={color} />
          {label}
        </span>
        <span className="text-xs text-muted-foreground @min-[72rem]/page:truncate">
          {detail ?? t("workshop.notReported")}
        </span>
      </div>
    </div>
  );
}

/**
 * Both shares since the widget began reading, up to five minutes. The readings
 * span the plot from the first, so the trend fills the cell from its second reading.
 */
function LoadTrend({ samples }: { samples: LoadSample[] }) {
  const trace = useChartEntrance("chart-draw");
  const { t, locale } = useI18n();
  const id = useId();
  const points = samples.map((one) => ({
    at: one.at,
    cpu: one.cpu === null ? null : one.cpu * 100,
    memory: one.memory === null ? null : one.memory * 100,
  }));
  const top = Math.max(100, ...points.map((point) => point.cpu ?? 0));
  const clock = new Intl.DateTimeFormat(locale, { timeStyle: "medium" });
  const cpuName = t("workshop.cpuLoad");
  const memoryName = t("workshop.memory");
  return (
    <figure className="flex min-h-16 flex-1 flex-col gap-1">
      <figcaption className="text-xs text-muted-foreground">
        {t("workshop.lastMinutesShort", { minutes: formatNumber(5) })}
      </figcaption>
      <div
        role="img"
        aria-label={t("workshop.loadTrend", {
          cpu: formatPercent(Math.round(points.at(-1)?.cpu ?? 0)),
          memory: formatPercent(Math.round(points.at(-1)?.memory ?? 0)),
        })}
        className="min-h-0 flex-1"
        onAnimationEnd={trace.onAnimationEnd}
      >
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={points} margin={CHART_MARGIN}>
            <ChartFill id={chartId("load-cpu", id)} color={CPU_COLOR} />
            <ChartFill id={chartId("load-memory", id)} color={MEMORY_COLOR} />
            <CartesianGrid {...CHART_GRID} />
            <XAxis dataKey="at" type="number" domain={["dataMin", "dataMax"]} hide />
            <YAxis
              domain={[0, top]}
              ticks={[0, 50, 100]}
              tick={CHART_TICK}
              tickFormatter={(value: number) => formatPercent(value)}
              axisLine={false}
              tickLine={false}
              width={40}
            />
            <Tooltip
              cursor={CHART_LINE_CURSOR}
              isAnimationActive={false}
              content={({ active, label }) => {
                const point = points.find((one) => one.at === label);
                if (!active || !point) return null;
                return (
                  <ChartTooltipCard title={clock.format(point.at)}>
                    <ChartTooltipRow
                      color={CPU_COLOR}
                      label={cpuName}
                      value={point.cpu === null ? "—" : formatPercent(Math.round(point.cpu))}
                    />
                    <ChartTooltipRow
                      color={MEMORY_COLOR}
                      label={memoryName}
                      value={point.memory === null ? "—" : formatPercent(Math.round(point.memory))}
                    />
                  </ChartTooltipCard>
                );
              }}
            />
            <Area
              className={trace.className}
              dataKey="memory"
              type="monotone"
              stroke={MEMORY_COLOR}
              strokeWidth={CHART_STROKE_WIDTH}
              fill={`url(#${chartId("load-memory", id)})`}
              activeDot={activeDot(MEMORY_COLOR)}
              isAnimationActive={false}
            />
            <Area
              className={trace.className}
              dataKey="cpu"
              type="monotone"
              stroke={CPU_COLOR}
              strokeWidth={CHART_STROKE_WIDTH}
              fill={`url(#${chartId("load-cpu", id)})`}
              activeDot={activeDot(CPU_COLOR)}
              isAnimationActive={false}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
