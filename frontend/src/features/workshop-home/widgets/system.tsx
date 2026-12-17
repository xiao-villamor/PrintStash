/**
 * The workshop's surroundings: the time and date where the browser is, and,
 * for administrators, how busy the machine running PrintStash is.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { Sparkline } from "@/components/statistics/sparkline";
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

/** How often the host is read, and how many readings the trend keeps: five minutes. */
const LOAD_INTERVAL = 5_000;
const LOAD_SAMPLES = 60;

interface LoadSample {
  /** The one-minute load as a share of the CPUs; above one means work is waiting. */
  cpu: number | null;
  memory: number | null;
}

interface LoadHistory {
  latest: HostLoad;
  samples: LoadSample[];
}

function sample(reading: HostLoad): LoadSample {
  return {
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
      const before = client.getQueryData<LoadHistory>(key)?.samples ?? [];
      return { latest, samples: [...before, sample(latest)].slice(-LOAD_SAMPLES) };
    },
    refetchInterval: LOAD_INTERVAL,
    staleTime: 0,
  });
}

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
        <div className="grid h-full grid-cols-2 content-start gap-x-6 gap-y-4 p-4">
          <LoadFigure
            label={t("workshop.cpuLoad")}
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
            trend={load.data.samples.map((one) => one.cpu)}
          />
          <LoadFigure
            label={t("workshop.memory")}
            share={latest.memory ? latest.memory.used_bytes / latest.memory.total_bytes : null}
            detail={
              latest.memory
                ? t("workshop.memoryUsed", {
                    used: formatBytes(latest.memory.used_bytes),
                    total: formatBytes(latest.memory.total_bytes),
                  })
                : null
            }
            trend={load.data.samples.map((one) => one.memory)}
          />
        </div>
      )}
    </Panel>
  );
}

function LoadFigure({
  label,
  share,
  detail,
  trend,
}: {
  label: string;
  share: number | null;
  detail: string | null;
  trend: (number | null)[];
}) {
  const { t } = useI18n();
  if (share === null) {
    return (
      <div className="grid content-start gap-1">
        <span className="text-xs text-muted-foreground">{label}</span>
        <span className="text-sm text-muted-foreground">{t("workshop.notReported")}</span>
      </div>
    );
  }
  return (
    <div className="grid min-w-0 content-start gap-2">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-2xl font-semibold tracking-tight tabular-nums">
        {formatPercent(Math.round(share * 100))}
      </span>
      <MeasureBar fraction={Math.min(1, share)} />
      {detail && <span className="truncate text-xs text-muted-foreground">{detail}</span>}
      {trend.length > 1 && (
        <Sparkline
          values={trend}
          max={Math.max(1, ...trend.map((value) => value ?? 0))}
          label={t("workshop.lastMinutes", { label, minutes: formatNumber(5) })}
          className="h-8"
        />
      )}
    </div>
  );
}
