import { useQueries } from "@tanstack/react-query";

import { useAnalyticsRefresh } from "@/components/statistics/use-analytics-refresh";
import { leadingQuery, reportQuery } from "@/components/statistics/use-ranking-reads";
import type { getMetricReport, MetricReport } from "@/lib/api/analytics";
import { overviewWindows } from "@/lib/statistics-overview";
import type { StatsRange } from "@/lib/stats-range";
import type { PrintStatisticsRead } from "@/types";

export interface Subject {
  value: string;
  label: string;
}

interface Read {
  data?: Awaited<ReturnType<typeof getMetricReport>>;
}

function reported({ data }: Read): MetricReport {
  return data && "rows" in data
    ? data
    : { rows: [], labels: { printers: {}, models: {}, collections: {} } };
}

function distinct(subjects: readonly Subject[]) {
  const known = new Map(subjects.map((subject) => [subject.value, subject]));
  return [...known.values()];
}

/** The groups of a report that it can name; one removed since has no name. */
function named(read: Read, key: "printer_id" | "collection_id", table: "printers" | "collections") {
  const { rows, labels } = reported(read);
  return rows.flatMap((row): Subject[] => {
    const id = row.keys[key];
    const label = id === null || id === undefined ? undefined : labels[table][String(id)];
    return label ? [{ value: String(id), label }] : [];
  });
}

/**
 * What printed in the range, to narrow it by. The page's statistics name only
 * the ten busiest of each kind, so the catalog's reports complete them.
 */
export function useRangeSubjects(range: StatsRange, stats: PrintStatisticsRead | undefined) {
  const window = overviewWindows(range, new Date())?.current;
  const period = { from: window?.from.toISOString(), to: window?.to.toISOString() };
  const [printers, materials, collections] = useQueries({
    queries: [
      reportQuery("monthly_printer_totals", period),
      reportQuery("material_consumption", period),
      leadingQuery("collection_totals", period),
    ],
  });
  useAnalyticsRefresh(() => {
    for (const read of [printers, materials, collections])
      void read.refetch({ cancelRefetch: false });
  });
  return {
    printers: distinct([
      ...(stats?.top_printers ?? []).flatMap((item) =>
        item.printer_id === null ? [] : [{ value: String(item.printer_id), label: item.name }],
      ),
      ...named(printers, "printer_id", "printers"),
    ]),
    collections: distinct([
      ...(stats?.top_collections ?? []).flatMap((item) =>
        item.collection_id === null
          ? []
          : [{ value: String(item.collection_id), label: item.name }],
      ),
      ...named(collections, "collection_id", "collections"),
    ]),
    materials: distinct(
      [
        ...(stats?.top_filaments ?? []).map((item) => item.material_type),
        ...reported(materials).rows.map((row) => row.keys.material_type),
      ].flatMap((type) => (type ? [{ value: String(type), label: String(type) }] : [])),
    ),
  };
}
