import { EmptyState } from "@/components/ui/empty-state";
import { useQueryClient } from "@tanstack/react-query";
import { Download, RefreshCw, ChartLine } from "lucide-react";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import {
  readCostReport,
  readCostReportExport,
  type ReportCut,
  type ReportFilters,
} from "@/lib/api/cost-reports";
import { saveBlob } from "@/lib/api/request";
import { onAuthChange } from "@/lib/auth";
import { getUser } from "@/lib/auth-store";
import { useAuth } from "@/lib/auth-context";
import { ApiError, parseApiError } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { reportStartDay } from "@/lib/stats-range";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { authorized, ReportAccessContext, useReportAccess, useReportRead } from "./access";
import { defaultDraft, resolveFilters, type ReportDraft } from "./filters";
import { PeriodPicker } from "./period-picker";
import { timestamp } from "./presentation";
import { References } from "./references";
import { Series } from "./series";
import { Loading, ReportError } from "./status";
import type { RecordGap } from "./setup-steps";
import { SetupChecklist } from "./setup";
import { PrintSummary, Reconcile } from "./summary";
import { ReportOverview } from "./overview";
import { reportText as t, type ReportMessage } from "./text";
import { reportView, reportViewLabel, type ReportView } from "./views";

function Export({ cut }: { cut: ReportCut }) {
  const access = useReportAccess();
  const controller = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  useLayoutEffect(() => () => controller.current?.abort(), []);

  async function download() {
    if (controller.current) return;
    const request = new AbortController();
    controller.current = request;
    const session = getSessionVersion();
    setPending(true);
    setError(null);
    try {
      const blob = await authorized(access, request.signal, (signal) =>
        readCostReportExport(cut, signal),
      );
      requireSessionVersion(session);
      request.signal.throwIfAborted();
      access.assertAllowed();
      if (getUser()?.is_superuser === false) {
        access.onDenied();
        return;
      }
      saveBlob(blob, "cost-report.zip");
    } catch (error) {
      if (!request.signal.aborted && getSessionVersion() === session)
        setError(parseApiError(error));
    } finally {
      controller.current = null;
      if (!request.signal.aborted) setPending(false);
    }
  }

  return (
    <>
      <Button
        size="sm"
        variant="outline"
        type="button"
        className="pointer-coarse:h-11"
        loading={pending}
        onClick={() => void download()}
      >
        <Download className="size-4" aria-hidden="true" />
        {t("export")}
      </Button>
      {error !== null && <ReportError error={error} fallback="exportFailed" />}
    </>
  );
}

/**
 * The applied report: the period and the report's actions, then the view that
 * the Costs tabs chose. Every view reads the same report, so moving between
 * them never asks for it again.
 */
function Results({
  filters,
  period,
  view,
  gap,
  onRecords,
  indicator,
  onIndicator,
}: {
  filters: ReportFilters;
  /** The period control, set in the report's bar. */
  period: ReactNode;
  view: ReportView;
  gap: RecordGap | null;
  /** Opens the records, all of them or only those that leave a gap. */
  onRecords: (gap: RecordGap | null) => void;
  indicator: string | null;
  onIndicator: (metric: ReportMessage) => void;
}) {
  useUiLocale();
  const query = useReportRead(["summary", filters], (signal) => readCostReport(filters, signal));
  const refresh = () => void query.refetch();
  const heading = useRef<HTMLHeadingElement>(null);
  const shownGap = useRef(gap);
  // The button that filters the records leaves the page with its view, so focus
  // follows to the records. A view chosen in the tabs keeps focus on its tab.
  useEffect(() => {
    if (shownGap.current === gap) return;
    shownGap.current = gap;
    if (view === "records") heading.current?.focus();
  }, [view, gap]);
  // The period stays reachable while a read is pending or failed: a capacity
  // error asks for a shorter range, and a slow read can be superseded.
  const bar = <div className="flex flex-wrap items-center gap-3">{period}</div>;
  if (query.isPending)
    return (
      <>
        {bar}
        <Loading />
      </>
    );
  if (query.isError)
    return (
      <>
        {bar}
        <ReportError error={query.error} fallback="reportFailed" retry={refresh} />
      </>
    );
  const { cut, days, totals } = query.data;
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          <h3 ref={heading} tabIndex={-1} className="sr-only">
            {t(reportViewLabel[view])}
          </h3>
          {period}
          <p className="text-xs text-muted-foreground">
            {t("asOf")}{" "}
            <time dateTime={cut.as_of} title={cut.as_of}>
              {timestamp(cut.as_of, cut.timezone)}
            </time>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            type="button"
            className="pointer-coarse:size-11"
            aria-label={t("refresh")}
            title={t("refresh")}
            loading={query.isFetching}
            onClick={refresh}
          >
            <RefreshCw className="size-4" aria-hidden="true" />
          </Button>
          <Export key={JSON.stringify(cut)} cut={cut} />
        </div>
      </div>
      {view === "summary" ? (
        <ReportOverview report={query.data} />
      ) : days.length === 0 ? (
        <div role="status">
          <EmptyState icon={ChartLine} title={t("empty")} className="rounded-lg border bg-card" />
        </div>
      ) : (
        <>
          {view === "prints" && (
            <>
              <SetupChecklist
                onRecords={onRecords}
                priced={totals.attempts.cost_coverage}
                measured={totals.attempts.energy.coverage}
                missing={query.data.attempts.map((attempt) => attempt.missing)}
              />
              <PrintSummary totals={totals} currency={cut.currency} />
            </>
          )}
          {view === "trends" && (
            <Series
              days={days}
              currency={cut.currency}
              indicator={indicator}
              onIndicator={onIndicator}
            />
          )}
          {view === "records" && (
            <>
              <References report={query.data} gap={gap} onClear={() => onRecords(null)} />
              <Reconcile ledger={totals.ledger} currency={cut.currency} />
            </>
          )}
        </>
      )}
    </>
  );
}

/** The report's period and view live in the URL, so leaving for a lot and coming back keeps them. */
function draftFrom(params: URLSearchParams, currency: string | null): ReportDraft {
  const fallback = defaultDraft(currency);
  return {
    start: reportStartDay(params) ?? fallback.start,
    through: params.get("through") ?? fallback.through,
    currency: params.get("currency") ?? fallback.currency,
  };
}

function Workspace({ currency }: { currency: string | null }) {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const applied = draftFrom(params, currency);
  const view = reportView(params);
  const gap = params.get("reportGap");
  const [picking, setPicking] = useState(false);
  const [timezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const resolved = resolveFilters(applied, timezone);
  const title = useId();

  function navigate(change: (next: URLSearchParams) => void) {
    const next = new URLSearchParams(params);
    change(next);
    router.replace(`${path}?${next}`, { resetScroll: false });
  }

  const period = (
    <PeriodPicker
      applied={applied}
      timezone={timezone}
      open={picking}
      onOpenChange={setPicking}
      onApply={(draft) =>
        navigate((next) => {
          if (next.get("range") !== "custom") next.delete("from");
          next.set("reportFrom", draft.start);
          next.set("through", draft.through);
          next.set("currency", draft.currency);
        })
      }
    />
  );

  return (
    <section aria-labelledby={title} className="grid min-w-0 grid-cols-1 gap-4">
      <h2 className="sr-only" id={title}>
        {t("title")}
      </h2>
      {resolved.error && (
        <div className="flex flex-wrap items-center gap-3">
          {period}
          <p role="alert" className="text-sm text-destructive">
            {t(resolved.error)}
          </p>
        </div>
      )}
      {resolved.filters && (
        <Results
          key={JSON.stringify(resolved.filters)}
          filters={resolved.filters}
          period={period}
          view={view}
          indicator={params.get("reportMetric")}
          onIndicator={(metric) => navigate((search) => search.set("reportMetric", metric))}
          gap={view === "records" && (gap === "review" || gap === "other") ? gap : null}
          onRecords={(filter) =>
            navigate((search) => {
              search.set("report", "records");
              if (filter) search.set("reportGap", filter);
              else search.delete("reportGap");
            })
          }
        />
      )}
    </section>
  );
}

function AdminReport({ currency, scope }: { currency: string | null; scope: string }) {
  const client = useQueryClient();
  const [denied, setDenied] = useState(false);
  const revoked = useRef(false);
  const [key] = useState(() => ["cost-reports", scope] as const);

  useEffect(() => () => client.removeQueries({ queryKey: key }), [client, key]);

  if (denied) return <ErrorState message={t("denied")} />;
  return (
    <ReportAccessContext.Provider
      value={{
        key,
        assertAllowed() {
          if (revoked.current) throw new DOMException("report_access_revoked", "AbortError");
        },
        onDenied() {
          revoked.current = true;
          setDenied(true);
          // Retire the entire read scope when any administrative endpoint denies access.
          client.removeQueries({ queryKey: key });
        },
      }}
    >
      <Workspace key={currency} currency={currency} />
    </ReportAccessContext.Provider>
  );
}

export function CostReportsPanel({ currency }: { currency: string | null }) {
  useUiLocale();
  const { user, loading } = useAuth();
  const instance = useId();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (loading) return <Loading />;
  if (!user?.is_superuser) return <ErrorState message={t("denied")} />;
  const scope = `${instance}:${user.id}:${session}`;
  return <AdminReport key={scope} scope={scope} currency={currency} />;
}
