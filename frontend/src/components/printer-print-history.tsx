import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { PrintFailureCategoryControl } from "@/components/print-failure-category";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ErrorState } from "@/components/ui/error-state";
import { inputClasses } from "@/components/ui/input";
import { OptionPicker } from "@/components/ui/option-picker";
import {
  getPrinterPrintHistory,
  getPrinterPrintHistoryJobs,
  PRINT_HISTORY_PAGE_SIZE,
  type FinishedPrintState,
  type PrintedRevision,
  type PrintHistoryTotals,
  type StatsPeriod,
} from "@/lib/api/statistics";
import { formatCurrency } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { usePrinters } from "@/lib/queries";

function focusJobsHeading(heading: HTMLElement | null) {
  heading?.focus();
}

const cell = "px-3 py-2 align-top";

function costLabel(cost: number | null, currency: string | null) {
  if (cost === null) return uiText("Unknown");
  return currency === null ? uiText("stats.costUnavailable") : formatCurrency(cost, currency);
}

function successLabel({ completed, failed }: PrintHistoryTotals) {
  const total = completed + failed;
  if (total === 0) return "—";
  return uiText("{rate} ({known} of {total})", {
    rate: formatNumber(completed / total, { style: "percent", maximumFractionDigits: 1 }),
    known: formatNumber(completed),
    total: formatNumber(total),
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
    <div className="flex flex-wrap items-center justify-end gap-2">
      <Button
        size="sm"
        variant="outline"
        disabled={offset === 0}
        onClick={() => onChange(offset - PRINT_HISTORY_PAGE_SIZE)}
      >
        {uiText("Previous page")}
      </Button>
      <span className="text-sm text-muted-foreground" aria-live="polite">
        {uiText("Page {page}", { page: formatNumber(offset / PRINT_HISTORY_PAGE_SIZE + 1) })}
      </span>
      <Button
        size="sm"
        variant="outline"
        disabled={!hasMore}
        onClick={() => onChange(offset + PRINT_HISTORY_PAGE_SIZE)}
      >
        {uiText("Next page")}
      </Button>
    </div>
  );
}

type JobFilter = { revision: number | "unknown" | null; label: string };

function HistoryJobs({
  printerId,
  period,
  endAt,
  currency,
  filter,
  onClear,
}: {
  printerId: number;
  period: StatsPeriod;
  endAt: string;
  currency: string | null;
  filter: JobFilter;
  onClear: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState<FinishedPrintState | null>(null);
  const date = new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  });
  const result = useQuery({
    queryKey: [
      "print-stats",
      "printer-jobs",
      printerId,
      period,
      endAt,
      filter.revision,
      state,
      offset,
    ],
    queryFn: ({ signal }) =>
      getPrinterPrintHistoryJobs(
        printerId,
        { period, endAt, revision: filter.revision, state, offset },
        { signal },
      ),
  });

  return (
    <Card>
      <CardHeader className="border-b p-4">
        <CardTitle tabIndex={-1} ref={focusJobsHeading} className="text-sm">
          {uiText("Print jobs")}
        </CardTitle>
        <div className="flex flex-wrap items-center gap-3">
          <label className="inline-flex items-center gap-2 text-sm">
            {uiText("Status")}
            <select
              className={`${inputClasses} h-9 w-auto`}
              value={state ?? ""}
              onChange={(event) => {
                const value = event.target.value;
                setState(
                  value === "completed" || value === "failed" || value === "cancelled"
                    ? value
                    : null,
                );
                setOffset(0);
              }}
            >
              <option value="">{uiText("All finished jobs")}</option>
              <option value="completed">{uiText("Completed")}</option>
              <option value="failed">{uiText("Failed")}</option>
              <option value="cancelled">{uiText("Cancelled")}</option>
            </select>
          </label>
          {filter.revision !== null && (
            <>
              <span className="break-all text-sm">{filter.label}</span>
              <Button size="sm" variant="outline" onClick={onClear}>
                {uiText("Clear revision filter")}
              </Button>
            </>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3 p-4">
        {result.isError ? (
          <ErrorState
            message={uiText("Failed to load print jobs.")}
            onRetry={() => void result.refetch()}
          />
        ) : result.data ? (
          <>
            {result.data.items.length === 0 ? (
              <p role="status" className="text-sm text-muted-foreground">
                {uiText("No matching jobs.")}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table aria-label={uiText("Print jobs")} className="w-full text-start text-sm">
                  <thead className="border-b text-start text-muted-foreground">
                    <tr>
                      {[
                        uiText("Print jobs"),
                        uiText("Revision"),
                        uiText("Date"),
                        uiText("Status"),
                        uiText("Frozen filament cost"),
                      ].map((label) => (
                        <th key={label} scope="col" className={`${cell} font-medium text-start`}>
                          {label}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {result.data.items.map((job) => (
                      <tr key={job.id}>
                        <td className={`${cell} wrap-anywhere`}>
                          {job.filename} <span className="text-muted-foreground">#{job.id}</span>
                        </td>
                        <td className={`${cell} wrap-anywhere`}>{revisionLabel(job.revision)}</td>
                        <td className={cell}>{date.format(new Date(job.occurred_at))}</td>
                        <td className={cell}>
                          <div className="flex flex-col gap-1">
                            <span>{stateLabel(job.state)}</span>
                            {job.failure_category && (
                              <PrintFailureCategoryControl
                                jobId={job.id}
                                category={job.failure_category}
                                onSaved={() => void result.refetch()}
                              />
                            )}
                          </div>
                        </td>
                        <td className={cell}>
                          {job.state === "completed" ? costLabel(job.cost, currency) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <HistoryPagination
              offset={offset}
              hasMore={result.data.has_more}
              onChange={setOffset}
            />
          </>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {uiText("Loading print jobs…")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function PrinterReport({
  printerId,
  period,
  currency,
}: {
  printerId: number;
  period: StatsPeriod;
  currency: string | null;
}) {
  const [page, setPage] = useState<{ offset: number; endAt?: string }>({ offset: 0 });
  const [filter, setFilter] = useState<JobFilter | null>(null);
  const result = useQuery({
    queryKey: ["print-stats", "printer", printerId, period, page],
    queryFn: ({ signal }) => getPrinterPrintHistory(printerId, { period, ...page }, { signal }),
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
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("Loading statistics…")}
      </p>
    );
  }
  const { totals, revisions, has_more: hasMore, end_at: endAt } = result.data;
  if (totals.completed + totals.failed + totals.cancelled === 0) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("No finished jobs for this printer in this period.")}
      </p>
    );
  }
  return (
    <>
      <Card>
        <CardHeader className="border-b p-4">
          <CardTitle className="text-sm">{uiText("Print outcomes")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 p-4">
          <dl className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <div>
              <dt className="text-xs text-muted-foreground">{uiText("Success rate")}</dt>
              <dd className="text-xl font-semibold">{successLabel(totals)}</dd>
            </div>
            {(["completed", "failed", "cancelled"] as const).map((state) => (
              <div key={state}>
                <dt className="text-xs text-muted-foreground">{stateLabel(state)}</dt>
                <dd className="text-xl font-semibold">{formatNumber(totals[state])}</dd>
              </div>
            ))}
            <div>
              <dt className="text-xs text-muted-foreground">{uiText("Frozen filament cost")}</dt>
              <dd className="text-xl font-semibold">{costLabel(totals.total_cost, currency)}</dd>
              <dd className="text-xs text-muted-foreground">{coverageLabel(totals)}</dd>
            </div>
          </dl>
          <p className="text-xs text-muted-foreground">
            {uiText("Success rate uses completed and failed jobs.")}{" "}
            {uiText("Costs are the amounts saved when jobs were completed.")}
          </p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader className="border-b p-4">
          <CardTitle className="text-sm">{uiText("G-code revisions")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 p-4">
          <div className="overflow-x-auto">
            <table aria-label={uiText("G-code revisions")} className="w-full text-sm">
              <thead className="border-b text-muted-foreground">
                <tr>
                  {[
                    uiText("Revision"),
                    uiText("Success rate"),
                    uiText("Cancelled"),
                    uiText("Frozen filament cost"),
                    uiText("Print jobs"),
                  ].map((label) => (
                    <th key={label} scope="col" className={`${cell} font-medium text-start`}>
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y">
                {revisions.map((row) => {
                  const id = row.revision?.file_id ?? "unknown";
                  const label = revisionLabel(row.revision);
                  return (
                    <tr key={id}>
                      <th scope="row" className={`${cell} text-start font-medium wrap-anywhere`}>
                        {label}
                        {row.revision && (
                          <span className="block text-xs font-normal text-muted-foreground">
                            {row.revision.label && `${row.revision.label} · `}
                            {row.revision.filename}
                          </span>
                        )}
                      </th>
                      <td className={cell}>{successLabel(row)}</td>
                      <td className={cell}>{formatNumber(row.cancelled)}</td>
                      <td className={cell}>
                        {costLabel(row.total_cost, currency)}
                        <span className="block text-xs text-muted-foreground">
                          {coverageLabel(row)}
                        </span>
                      </td>
                      <td className={cell}>
                        <Button
                          size="sm"
                          variant="outline"
                          aria-pressed={filter?.revision === id}
                          onClick={() => setFilter({ revision: id, label })}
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
          <HistoryPagination
            offset={page.offset}
            hasMore={hasMore}
            onChange={(offset) => setPage({ offset, endAt })}
          />
          <Button
            size="sm"
            variant="outline"
            aria-pressed={filter?.revision === null}
            onClick={() => setFilter({ revision: null, label: "" })}
          >
            {uiText("View all finished jobs")}
          </Button>
        </CardContent>
      </Card>
      {filter && (
        <HistoryJobs
          key={`${endAt}:${filter.revision ?? "all"}`}
          printerId={printerId}
          period={period}
          endAt={endAt}
          currency={currency}
          filter={filter}
          onClear={() => setFilter({ revision: null, label: "" })}
        />
      )}
    </>
  );
}

export function PrinterPrintHistory({
  period,
  currency,
}: {
  period: StatsPeriod;
  currency: string | null;
}) {
  const [printerId, setPrinterId] = useState<number | null>(null);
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
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("No registered printers.")}
      </p>
    );
  }
  const selected = printers.data.find((printer) => printer.id === printerId);
  return (
    <div className="space-y-4">
      <div className="max-w-sm">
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
          key={`${selected.id}:${period}`}
          printerId={selected.id}
          period={period}
          currency={currency}
        />
      )}
    </div>
  );
}
