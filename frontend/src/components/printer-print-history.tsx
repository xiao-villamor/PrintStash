import { ChartBar } from "@/components/statistics/chart-bar";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";

import { printErrorText } from "@/features/printers/print-error";
import { PrintFailureCategoryControl } from "@/components/print-failure-category";
import { PrintTimelapse } from "@/features/printers/bambu";
import { finishPhotoOf, PrintPhoto, PrintReviewControl } from "@/features/printers/outcomes";
import { SortableHeader } from "@/components/statistics/sortable-header";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { SummaryStrip } from "@/components/statistics/summary-strip";
import { useAnalyticsRefresh } from "@/components/statistics/use-analytics-refresh";
import { Button } from "@/components/ui/button";
import { Chip } from "@/components/ui/chip";
import { ErrorState } from "@/components/ui/error-state";
import { inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { OptionPicker } from "@/components/ui/option-picker";
import { Skeleton } from "@/components/ui/skeleton";
import { getMetricReport, type MetricReportRow } from "@/lib/api/analytics";
import {
  getPrinterPrintHistory,
  getPrinterPrintHistoryJobs,
  PRINT_HISTORY_PAGE_SIZE,
  type FinishedPrintState,
  type PrinterPrintHistoryJob,
  type PrintedRevision,
  type PrintHistoryTotals,
} from "@/lib/api/statistics";
import { formatMoney } from "@/lib/currency";
import { failureCategoryLabel } from "@/lib/failure-categories";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { usePrinters } from "@/lib/queries";
import { overviewWindows } from "@/lib/statistics-overview";
import { statsRangeKey, statsWindow, type StatsRange } from "@/lib/stats-range";
import { nextSort, sortRows, type SortState } from "@/lib/table-sort";
import { cn } from "@/lib/utils";
import "./printer-print-history.css";

function focusJobsHeading(heading: HTMLElement | null) {
  heading?.focus();
}

function costLabel(cost: number | null, currency: string | null) {
  if (cost === null) return uiText("Unknown");
  return currency === null ? uiText("stats.costUnavailable") : formatMoney(cost, currency);
}

function rateOf({ completed, failed }: PrintHistoryTotals) {
  const decided = completed + failed;
  return decided === 0 ? null : completed / decided;
}

function percent(rate: number) {
  return formatNumber(rate, { style: "percent", maximumFractionDigits: 1 });
}

function successLabel(totals: PrintHistoryTotals) {
  const rate = rateOf(totals);
  if (rate === null) return "—";
  return uiText("{rate} ({known} of {total})", {
    rate: percent(rate),
    known: formatNumber(totals.completed),
    total: formatNumber(totals.completed + totals.failed),
  });
}

function coverageLabel({ known_cost, completed }: PrintHistoryTotals) {
  return uiText("{known} of {total} completed with known cost", {
    known: formatNumber(known_cost),
    total: formatNumber(completed),
  });
}

function revisionLabel(revision: PrintedRevision | null) {
  if (!revision) return uiText("Unknown revision");
  return uiText("{model} · v{version}", {
    model: revision.model_name,
    version: formatNumber(revision.version),
  });
}

function stateLabel(state: FinishedPrintState) {
  switch (state) {
    case "completed":
      return uiText("Completed");
    case "failed":
      return uiText("Failed");
    case "cancelled":
      return uiText("Cancelled");
  }
}

const STATE_TONE = {
  completed: "success",
  failed: "destructive",
  cancelled: "neutral",
} as const satisfies Record<FinishedPrintState, "success" | "destructive" | "neutral">;

function HistoryPagination({
  offset,
  hasMore,
  onChange,
}: {
  offset: number;
  hasMore: boolean;
  onChange: (offset: number) => void;
}) {
  if (offset === 0 && !hasMore) return null;
  return (
    <div className="flex flex-wrap items-center justify-end gap-2 border-t px-4 py-2">
      <Button
        size="xs"
        variant="outline"
        disabled={offset === 0}
        onClick={() => onChange(offset - PRINT_HISTORY_PAGE_SIZE)}
      >
        {uiText("Previous page")}
      </Button>
      <span className="text-xs text-muted-foreground" aria-live="polite">
        {uiText("Page {page}", { page: formatNumber(offset / PRINT_HISTORY_PAGE_SIZE + 1) })}
      </span>
      <Button
        size="xs"
        variant="outline"
        disabled={!hasMore}
        onClick={() => onChange(offset + PRINT_HISTORY_PAGE_SIZE)}
      >
        {uiText("Next page")}
      </Button>
    </div>
  );
}

function PrintJobDialog({
  job,
  printerId,
  facts,
  onClose,
}: {
  job: PrinterPrintHistoryJob;
  printerId: number;
  facts: string;
  onClose: () => void;
}) {
  return (
    <Modal open onClose={onClose} title={job.filename} description={facts} className="max-w-120">
      <div className="flex flex-col items-start gap-4 text-sm">
        <Chip tone={STATE_TONE[job.state]}>{stateLabel(job.state)}</Chip>
        <PrintPhoto
          photo={finishPhotoOf({ ...job, finished_at: job.occurred_at }, printerId, job.filename)}
          className="w-40"
        />
        <PrintReviewControl job={job} modelId={null} variant="prompt" />
      </div>
    </Modal>
  );
}

function HistoryJobRow({
  job,
  printerId,
  canAttach,
  occurredAt,
  currency,
  asks,
  onOpen,
  onSaved,
}: {
  job: PrinterPrintHistoryJob;
  printerId: number;
  canAttach: boolean;
  occurredAt: string;
  currency: string | null;
  asks: boolean;
  onOpen: () => void;
  onSaved: () => void;
}) {
  return (
    <tr className="border-t align-middle hover:bg-muted/50">
      <td className="py-2.5 pl-4 pr-2 wrap-anywhere">
        <PrintPhoto
          photo={finishPhotoOf({ ...job, finished_at: job.occurred_at }, printerId, job.filename)}
          className="float-right ml-3"
        />
        <button
          type="button"
          aria-haspopup="dialog"
          className="rounded-sm text-start hover:underline focus-visible:ring-2 focus-visible:ring-ring"
          onClick={onOpen}
        >
          {job.filename}
        </button>{" "}
        <span className="font-mono text-xs text-muted-foreground">#{job.id}</span>
        {canAttach && job.state === "completed" && (
          <PrintTimelapse
            printerId={printerId}
            jobId={job.id}
            filename={job.filename}
            date={occurredAt}
          />
        )}
      </td>
      <td className="px-2 wrap-anywhere">{revisionLabel(job.revision)}</td>
      <td className="whitespace-nowrap px-2 font-mono text-xs tabular-nums">{occurredAt}</td>
      <td className="px-2 py-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <Chip tone={STATE_TONE[job.state]}>{stateLabel(job.state)}</Chip>
          {(job.review || asks) && <PrintReviewControl job={job} modelId={null} variant="prompt" />}
          {job.failure_category && !job.review && (
            <PrintFailureCategoryControl
              jobId={job.id}
              category={job.failure_category}
              onSaved={onSaved}
            />
          )}
        </div>
        {job.state === "failed" && job.error && (
          <p className="mt-1 text-xs text-muted-foreground wrap-anywhere">
            {printErrorText(job.error)}
          </p>
        )}
      </td>
      <td className="pl-2 pr-4 text-right font-mono tabular-nums">
        <span
          aria-hidden
          className="font-sans text-xs text-muted-foreground @min-[44rem]/history:hidden"
        >
          {uiText("Filament cost")}{" "}
        </span>
        {job.state === "completed" ? costLabel(job.cost, currency) : "—"}
      </td>
    </tr>
  );
}

function finishedState(value: string | null): FinishedPrintState | null {
  return value === "completed" || value === "failed" || value === "cancelled" ? value : null;
}

function useHistoryParam<Value extends string | number>(
  name: "printer" | "state",
  read: (value: string | null) => Value | null,
): [Value | null, (value: Value | null) => void] {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  return [
    read(params.get(name)),
    (value) => {
      const next = new URLSearchParams(params);
      if (value === null) next.delete(name);
      else next.set(name, String(value));
      router.replace(`${path}?${next}`, { resetScroll: false });
    },
  ];
}

type JobFilter = { revision: number | "unknown"; label: string } | null;

function HistoryJobs({
  printerId,
  canAttach,
  range,
  endAt,
  currency,
  filter,
  onClear,
}: {
  printerId: number;
  canAttach: boolean;
  range: StatsRange;
  endAt: string;
  currency: string | null;
  filter: JobFilter;
  onClear: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const [state, setState] = useHistoryParam("state", finishedState);
  const date = new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  });
  const revision = filter?.revision ?? null;
  const [openId, setOpenId] = useState<number | null>(null);
  const result = useQuery({
    queryKey: [
      "print-stats",
      "printer-jobs",
      printerId,
      statsRangeKey(range),
      endAt,
      revision,
      state,
      offset,
    ],
    queryFn: ({ signal }) =>
      getPrinterPrintHistoryJobs(
        printerId,
        { window: statsWindow(range, new Date()), endAt, revision, state, offset },
        { signal },
      ),
  });

  const opened = result.data?.items.find((job) => job.id === openId);
  return (
    <StatsPanel
      title={
        <span tabIndex={-1} ref={filter ? focusJobsHeading : undefined}>
          {uiText("Print jobs")}
        </span>
      }
      status={
        <div className="flex flex-wrap items-center gap-3">
          {filter && (
            <span className="inline-flex items-center gap-1 rounded-full bg-foreground/10 py-0.5 pl-2.5 pr-1 text-xs text-foreground">
              <span className="break-all">{filter.label}</span>
              <button
                type="button"
                className="rounded-full p-0.5 hover:bg-foreground/10"
                aria-label={uiText("Clear revision filter")}
                onClick={onClear}
              >
                <X aria-hidden className="size-3" />
              </button>
            </span>
          )}
          <label className="inline-flex items-center gap-2">
            {uiText("Status")}
            <select
              className={cn(inputClasses, "h-8 w-auto text-sm text-foreground")}
              value={state ?? ""}
              onChange={(event) => {
                setState(finishedState(event.target.value));
                setOffset(0);
              }}
            >
              <option value="">{uiText("All finished jobs")}</option>
              <option value="completed">{uiText("Completed")}</option>
              <option value="failed">{uiText("Failed")}</option>
              <option value="cancelled">{uiText("Cancelled")}</option>
            </select>
          </label>
        </div>
      }
    >
      {result.isError ? (
        <div className="p-4">
          <ErrorState
            message={uiText("Failed to load print jobs.")}
            onRetry={() => void result.refetch()}
          />
        </div>
      ) : result.data ? (
        <>
          {result.data.items.length === 0 ? (
            <p role="status" className="px-4 py-6 text-sm text-muted-foreground">
              {uiText("No matching jobs.")}
            </p>
          ) : (
            <div className="@container/history relative overflow-x-auto">
              <table aria-label={uiText("Print jobs")} className="history-jobs w-full text-sm">
                <thead className="@max-[44rem]/history:sr-only">
                  <tr className="text-left text-xs text-muted-foreground">
                    <th scope="col" className="py-2.5 pl-4 pr-2 font-medium">
                      {uiText("Print jobs")}
                    </th>
                    <th scope="col" className="px-2 font-medium">
                      {uiText("Revision")}
                    </th>
                    <th scope="col" className="px-2 font-medium">
                      {uiText("Date")}
                    </th>
                    <th scope="col" className="px-2 font-medium">
                      {uiText("Status")}
                    </th>
                    <th scope="col" className="pl-2 pr-4 text-right font-medium">
                      {uiText("Filament cost")}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {result.data.items.map((job, index) => (
                    <HistoryJobRow
                      canAttach={canAttach}
                      key={job.id}
                      job={job}
                      printerId={printerId}
                      occurredAt={date.format(new Date(job.occurred_at))}
                      currency={currency}
                      asks={offset === 0 && index === 0}
                      onOpen={() => setOpenId(job.id)}
                      onSaved={() => void result.refetch()}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <HistoryPagination offset={offset} hasMore={result.data.has_more} onChange={setOffset} />
          {opened && (
            <PrintJobDialog
              job={opened}
              printerId={printerId}
              facts={[
                revisionLabel(opened.revision),
                date.format(new Date(opened.occurred_at)),
                opened.state === "completed" && costLabel(opened.cost, currency),
              ]
                .filter(Boolean)
                .join(" · ")}
              onClose={() => setOpenId(null)}
            />
          )}
        </>
      ) : (
        <p role="status" className="px-4 py-6 text-sm text-muted-foreground">
          {uiText("Loading print jobs…")}
        </p>
      )}
    </StatsPanel>
  );
}

function failedCount(row: MetricReportRow) {
  const value = row.values.failed;
  return value && "value" in value ? (value.value ?? 0) : 0;
}

function causeCounts(data: { rows: MetricReportRow[] } | { status: "unavailable" } | undefined) {
  if (!data || !("rows" in data)) return null;
  const counts = new Map<string, number>();
  for (const row of data.rows) {
    const count = failedCount(row);
    if (count > 0) counts.set(String(row.keys.failure_category ?? "unknown"), count);
  }
  return counts;
}

/** What this printer's failures were, against how often each cause happens fleet-wide. */
function FailureCauses({ printerId, range }: { printerId: number; range: StatsRange }) {
  const [now] = useState(() => new Date());
  const span = overviewWindows(range, now)?.current;
  const filters = span ? { from: span.from.toISOString(), to: span.to.toISOString() } : {};
  const printer = useQuery({
    queryKey: ["print-stats", "printer-causes", printerId, statsRangeKey(range)],
    queryFn: ({ signal }) =>
      getMetricReport("failures_by_category", { ...filters, printer: String(printerId) }, signal),
    retry: false,
  });
  const fleet = useQuery({
    queryKey: ["print-stats", "fleet-causes", statsRangeKey(range)],
    queryFn: ({ signal }) => getMetricReport("failures_by_category", filters, signal),
    retry: false,
  });
  const client = useQueryClient();
  // A corrected cause reaches these counts only after the server projects it.
  useAnalyticsRefresh(() => {
    void client.invalidateQueries({ queryKey: ["print-stats", "printer-causes"] });
    void client.invalidateQueries({ queryKey: ["print-stats", "fleet-causes"] });
  });
  const mine = causeCounts(printer.data);
  const everyone = causeCounts(fleet.data);
  const causes = [...(mine ?? new Map<string, number>())].sort((left, right) => right[1] - left[1]);
  const total = causes.reduce((sum, [, count]) => sum + count, 0);
  return (
    <StatsPanel title={uiText("stats.failureCauses")}>
      {printer.isPending ? (
        <div className="space-y-3 p-4">
          <Skeleton className="h-5" />
          <Skeleton className="h-5" />
        </div>
      ) : mine === null ? (
        <p className="px-4 py-6 text-sm text-muted-foreground">
          {uiText("stats.causesUnavailable")}
        </p>
      ) : causes.length === 0 ? (
        <p className="px-4 py-6 text-sm text-muted-foreground">{uiText("stats.noFailures")}</p>
      ) : (
        <ul className="flex flex-col gap-3 px-4 py-3.5">
          {causes.map(([category, count]) => {
            const fleetCount = everyone?.get(category);
            return (
              <li key={category} className="flex flex-col gap-1.5">
                <div className="flex items-baseline justify-between gap-2 text-sm">
                  <span>{failureCategoryLabel(category) ?? category}</span>
                  <span className="font-mono tabular-nums">
                    {formatNumber(count)}
                    {fleetCount !== undefined && (
                      <span className="ml-1.5 text-xs text-muted-foreground">
                        {uiText("stats.ofFleet", { count: formatNumber(fleetCount) })}
                      </span>
                    )}
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-muted">
                  <ChartBar
                    className="h-1.5 rounded-full bg-destructive"
                    style={{ width: `${(count / Math.max(fleetCount ?? total, count)) * 100}%` }}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </StatsPanel>
  );
}

type RevisionSort = "name" | "rate" | "cancelled" | "cost";

function revisionSortLabel(key: RevisionSort) {
  switch (key) {
    case "name":
      return uiText("Revision");
    case "rate":
      return uiText("Success rate");
    case "cancelled":
      return uiText("Cancelled");
    case "cost":
      return uiText("Filament cost");
  }
}

function RevisionsPanel({
  revisions,
  hasMore,
  offset,
  currency,
  filter,
  onPage,
  onFilter,
}: {
  revisions: (PrintHistoryTotals & { revision: PrintedRevision | null })[];
  hasMore: boolean;
  offset: number;
  currency: string | null;
  filter: JobFilter;
  onPage: (offset: number) => void;
  onFilter: (filter: JobFilter) => void;
}) {
  // Worst first by default: the revision to look at is the one failing most often.
  const [sort, setSort] = useState<SortState<RevisionSort>>({ key: "rate", direction: "asc" });
  const worstFirst = [...revisions].sort((left, right) => right.failed - left.failed);
  const ordered = sortRows(
    worstFirst,
    (row) => {
      switch (sort.key) {
        case "name":
          return revisionLabel(row.revision);
        case "rate":
          return rateOf(row);
        case "cancelled":
          return row.cancelled;
        case "cost":
          return row.total_cost;
      }
    },
    sort.direction,
  );
  const header = (key: RevisionSort, label: string, className: string, align: "start" | "end") => (
    <SortableHeader
      label={label}
      active={sort.key === key}
      direction={sort.direction}
      align={align}
      className={className}
      onSort={() =>
        setSort((current) =>
          nextSort(current, key, key === "name" || key === "rate" ? "asc" : "desc"),
        )
      }
    />
  );
  return (
    <StatsPanel
      title={uiText("G-code revisions")}
      status={
        sort.key === "rate" && sort.direction === "asc"
          ? uiText("stats.worstFirst")
          : uiText("stats.rankedBy", { measure: revisionSortLabel(sort.key) })
      }
      className="@min-[68rem]/page:col-span-2"
    >
      <div className="@container/history relative overflow-x-auto">
        <table aria-label={uiText("G-code revisions")} className="history-revisions w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              {header("name", uiText("Revision"), "py-2.5 pl-4 pr-2", "start")}
              {header("rate", uiText("Success rate"), "w-2/5 px-2", "start")}
              {header("cancelled", uiText("Cancelled"), "px-2", "end")}
              {header("cost", uiText("Filament cost"), "px-2", "end")}
              <th scope="col" className="pl-2 pr-4 @max-[44rem]/history:sr-only">
                <span className="sr-only">{uiText("Print jobs")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {ordered.map((row) => {
              const id = row.revision?.file_id ?? "unknown";
              const label = revisionLabel(row.revision);
              const rate = rateOf(row);
              return (
                <tr key={id} className="border-t align-middle hover:bg-muted/50">
                  <th scope="row" className="py-2.5 pl-4 pr-2 text-left font-normal wrap-anywhere">
                    <div className="font-medium">{label}</div>
                    {row.revision && (
                      <div className="text-xs text-muted-foreground">
                        {row.revision.label && `${row.revision.label} · `}
                        {row.revision.filename}
                      </div>
                    )}
                  </th>
                  <td className="px-2">
                    <div className="flex items-center gap-2.5">
                      <div className="h-1.5 flex-1 rounded-full bg-muted">
                        {rate !== null && (
                          <ChartBar
                            className="h-1.5 rounded-full bg-chart-1"
                            style={{ width: `${rate * 100}%` }}
                          />
                        )}
                      </div>
                      <span className="whitespace-nowrap text-right font-mono text-xs tabular-nums">
                        {successLabel(row)}
                      </span>
                    </div>
                  </td>
                  <td className="px-2 text-right font-mono tabular-nums">
                    <span
                      aria-hidden
                      className="font-sans text-xs text-muted-foreground @min-[44rem]/history:hidden"
                    >
                      {uiText("Cancelled")}{" "}
                    </span>
                    {formatNumber(row.cancelled)}
                  </td>
                  <td className="px-2 text-right">
                    <div className="font-mono tabular-nums">
                      <span
                        aria-hidden
                        className="font-sans text-xs text-muted-foreground @min-[44rem]/history:hidden"
                      >
                        {uiText("Filament cost")}{" "}
                      </span>
                      {costLabel(row.total_cost, currency)}
                    </div>
                    <div className="text-xs text-muted-foreground">{coverageLabel(row)}</div>
                  </td>
                  <td className="py-1.5 pl-2 pr-4 text-right">
                    <Button
                      size="xs"
                      variant="outline"
                      aria-pressed={filter?.revision === id}
                      onClick={() => onFilter({ revision: id, label })}
                    >
                      {uiText("View jobs")}
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <HistoryPagination offset={offset} hasMore={hasMore} onChange={onPage} />
    </StatsPanel>
  );
}

function PrinterReport({
  printerId,
  canAttach,
  range,
  currency,
}: {
  printerId: number;
  canAttach: boolean;
  range: StatsRange;
  currency: string | null;
}) {
  const [page, setPage] = useState<{ offset: number; endAt?: string }>({ offset: 0 });
  const [filter, setFilter] = useState<JobFilter>(null);
  const result = useQuery({
    queryKey: ["print-stats", "printer", printerId, statsRangeKey(range), page],
    queryFn: ({ signal }) =>
      getPrinterPrintHistory(
        printerId,
        { window: statsWindow(range, new Date()), ...page },
        { signal },
      ),
  });

  if (result.isError) {
    return (
      <ErrorState
        message={uiText("Failed to load printer history.")}
        onRetry={() => void result.refetch()}
      />
    );
  }
  if (!result.data) {
    return (
      <div role="status" aria-label={uiText("Loading statistics…")} className="space-y-4">
        <Skeleton className="h-16" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  const { totals, revisions, has_more: hasMore, end_at: endAt } = result.data;
  if (totals.completed + totals.failed + totals.cancelled === 0) {
    return (
      <p
        role="status"
        className="rounded-lg border bg-card px-4 py-6 text-sm text-muted-foreground"
      >
        {uiText("No finished jobs for this printer in this period.")}
      </p>
    );
  }
  const rate = rateOf(totals);
  return (
    <>
      <SummaryStrip
        items={[
          {
            label: uiText("Success rate"),
            value: rate === null ? "—" : percent(rate),
            change: null,
            better: "up",
          },
          {
            label: uiText("Completed"),
            value: formatNumber(totals.completed),
            change: null,
            better: "up",
          },
          {
            label: uiText("Failed"),
            value: formatNumber(totals.failed),
            change: null,
            better: "down",
          },
          {
            label: uiText("Cancelled"),
            value: formatNumber(totals.cancelled),
            change: null,
            better: "neither",
          },
          {
            label: uiText("Filament cost"),
            note: totals.known_cost < totals.completed ? coverageLabel(totals) : undefined,
            value: costLabel(totals.total_cost, currency),
            change: null,
            better: "neither",
          },
        ]}
      />
      <div className="grid items-start gap-4 @min-[68rem]/page:grid-cols-3">
        <RevisionsPanel
          revisions={revisions}
          hasMore={hasMore}
          offset={page.offset}
          currency={currency}
          filter={filter}
          onPage={(offset) => setPage({ offset, endAt })}
          onFilter={setFilter}
        />
        <FailureCauses printerId={printerId} range={range} />
      </div>
      <HistoryJobs
        canAttach={canAttach}
        key={`${endAt}:${filter?.revision ?? "all"}`}
        printerId={printerId}
        range={range}
        endAt={endAt}
        currency={currency}
        filter={filter}
        onClear={() => setFilter(null)}
      />
      <p className="text-xs text-muted-foreground">
        {uiText("Success rate uses completed and failed jobs.")}{" "}
        {uiText("Costs are the amounts saved when jobs were completed.")}
      </p>
    </>
  );
}

export function PrinterPrintHistory({
  range,
  currency,
}: {
  range: StatsRange;
  currency: string | null;
}) {
  const [printerId, setPrinterId] = useHistoryParam("printer", Number);
  const printers = usePrinters();
  if (printers.isError) {
    return (
      <ErrorState
        message={uiText("Failed to load printers.")}
        onRetry={() => void printers.refetch()}
      />
    );
  }
  if (!printers.data) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("Loading printers…")}
      </p>
    );
  }
  if (printers.data.length === 0) {
    return (
      <p
        role="status"
        className="rounded-lg border bg-card px-4 py-6 text-sm text-muted-foreground"
      >
        {uiText("No registered printers.")}
      </p>
    );
  }
  // The first printer opens straight away; picking one is a switch, not a gate.
  const selected = printers.data.find((printer) => printer.id === printerId) ?? printers.data[0];
  return (
    <div className="space-y-4">
      <div className="w-72 max-w-full">
        <OptionPicker
          label={uiText("Printer")}
          placeholder={uiText("build.choosePrinter")}
          options={printers.data.map(({ id, name }) => ({ value: id, label: name }))}
          value={selected?.id ?? null}
          onChange={setPrinterId}
        />
      </div>
      {selected && (
        <PrinterReport
          canAttach={selected.provider === "bambu_lan" && selected.access.can_admin}
          key={`${selected.id}:${statsRangeKey(range)}`}
          printerId={selected.id}
          range={range}
          currency={currency}
        />
      )}
    </div>
  );
}
