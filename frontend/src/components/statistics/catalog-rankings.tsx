import { useQueries } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";

import { Held } from "@/components/statistics/held";
import { RankingTable } from "@/components/statistics/ranking-table";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import type { StatsRange } from "@/lib/stats-range";
import { getMetricReport, type MetricReport, type MetricReportRow } from "@/lib/api/analytics";
import { formatCurrency } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { groupName, materialName, printerTotals } from "@/lib/catalog-panels";
import { overviewWindows } from "@/lib/statistics-overview";

const REPORTS = [
  "top_models",
  "monthly_printer_totals",
  "material_consumption",
  "collection_totals",
] as const;

/** A reading, or null when the catalog measured nothing for it. */
function measured(row: MetricReportRow, name: string) {
  const value = row.values[name];
  return value && "value" in value ? value.value : null;
}

/** A cell for a reading that may be unknown: unknown reads "—", never zero. */
function cell(value: number | null, format: (value: number) => string) {
  return { shown: value === null ? "—" : format(value), value };
}

function kilograms(value: number) {
  return `${formatNumber(value, { maximumFractionDigits: 2 })} kg`;
}

/**
 * Rankings read from the statistics catalog: Models, printers, materials and
 * collections for the period, each named as it is now and limited to what the
 * viewer may see. Without the analytics projection it renders `fallback`.
 */
export function CatalogRankings({
  range,
  currency,
  fallback,
  onFallbackChange,
}: {
  range: StatsRange;
  currency: string | null;
  fallback: ReactNode;
  /** Told whether the legacy rankings are showing, for controls that only apply to them. */
  onFallbackChange?: (showing: boolean) => void;
}) {
  const windows = overviewWindows(range, new Date());
  const from = windows?.current.from.toISOString();
  const to = windows?.current.to.toISOString();
  const reads = useQueries({
    queries: REPORTS.map((metric) => ({
      queryKey: ["statistics-rankings", metric, from, to] as const,
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        getMetricReport(metric, { from, to }, signal),
      staleTime: 30_000,
    })),
  });
  const showingFallback = reads.some((read) => read.data !== undefined && "status" in read.data);
  useEffect(() => onFallbackChange?.(showingFallback), [onFallbackChange, showingFallback]);
  if (showingFallback) return fallback;
  if (reads.some((read) => read.isError))
    return (
      <ErrorState
        layout="block"
        message={uiText("Failed to load statistics.")}
        retryLabel={uiText("Retry")}
        onRetry={() => reads.forEach((read) => void read.refetch())}
      />
    );
  const reports = reads.flatMap((read) => (read.data && "rows" in read.data ? [read.data] : []));
  return (
    <Held
      waiting={reports.length < REPORTS.length}
      placeholder={
        <div className="grid gap-4 lg:grid-cols-2" aria-busy>
          {REPORTS.map((metric) => (
            <Skeleton key={metric} className="h-64" />
          ))}
        </div>
      }
    >
      {() => <Rankings reports={reports} currency={currency} />}
    </Held>
  );
}

function Rankings({ reports, currency }: { reports: MetricReport[]; currency: string | null }) {
  const [models, printers, materials, collections] = reports;
  const money = (value: number) =>
    currency ? formatCurrency(value, currency) : formatNumber(value, { maximumFractionDigits: 2 });
  const count = (value: number) => formatNumber(value);

  return (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      <RankingTable
        title={uiText("Most printed models")}
        nameLabel={uiText("Model")}
        measureLabel={uiText("Prints")}
        formatMeasure={count}
        columns={[]}
        rows={models.rows.map((row) => {
          const id = String(row.keys.model_id);
          const { label, unknown } = groupName(
            models.labels.models,
            row.keys.model_id,
            "dashboards.unknownModel",
            "dashboards.unknownModel",
          );
          return {
            key: id,
            name: unknown ? (
              label
            ) : (
              <Link href={`/models/${id}`} className="hover:underline">
                {label}
              </Link>
            ),
            label,
            unknown,
            measure: measured(row, "completed") ?? 0,
            cells: [],
          };
        })}
      />
      <RankingTable
        title={uiText("Printer workload")}
        nameLabel={uiText("Printer")}
        measureLabel={uiText("Prints")}
        formatMeasure={count}
        columns={[uiText("Success rate"), uiText("Filament")]}
        rows={printerTotals(printers.rows).map((printer) => {
          const decided = printer.completed + printer.failed;
          const rate = decided ? printer.completed / decided : null;
          const { label, unknown } = groupName(
            printers.labels.printers,
            printer.id || null,
            "dashboards.noPrinter",
            "dashboards.unknownPrinter",
          );
          return {
            key: printer.id,
            label,
            unknown,
            name: unknown ? (
              label
            ) : (
              <Link href={`/printers/${printer.id}`} className="hover:underline">
                {label}
              </Link>
            ),
            measure: printer.completed,
            cells: [
              cell(rate, (value) => `${formatNumber(value * 100, { maximumFractionDigits: 1 })}%`),
              cell(printer.filamentKg, kilograms),
            ],
          };
        })}
      />
      <RankingTable
        title={uiText("Filament usage")}
        nameLabel={uiText("Material")}
        measureLabel={uiText("Filament weight")}
        formatMeasure={kilograms}
        columns={[]}
        rows={materials.rows.map((row) => {
          const { label, detail, unknown } = materialName(row);
          return {
            key: `${String(row.keys.material_type)}:${String(row.keys.material_brand)}`,
            name: label,
            label,
            detail,
            unknown,
            measure: measured(row, "filament_kg") ?? 0,
            cells: [],
          };
        })}
      />
      <RankingTable
        title={uiText("Top collections")}
        nameLabel={uiText("Collection")}
        measureLabel={uiText("Prints")}
        formatMeasure={count}
        columns={[uiText("Print hours"), uiText("Cost")]}
        rows={collections.rows.map((row) => {
          const { label, unknown } = groupName(
            collections.labels.collections,
            row.keys.collection_id,
            "dashboards.noCollection",
            "dashboards.unknownCollection",
          );
          return {
            key: String(row.keys.collection_id),
            name: label,
            label,
            unknown,
            measure: measured(row, "completed") ?? 0,
            cells: [
              cell(
                measured(row, "print_hours"),
                (value) => `${formatNumber(value, { maximumFractionDigits: 1 })} h`,
              ),
              cell(measured(row, "total_cost"), money),
            ],
          };
        })}
      />
    </div>
  );
}
