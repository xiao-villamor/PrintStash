import { uiText } from "@/lib/locale";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, RefreshCw } from "lucide-react";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
} from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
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
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { authorized, ReportAccessContext, useReportAccess, useReportRead } from "./access";
import { defaultDraft, resolveFilters, type ReportDraft } from "./filters";
import { timestamp } from "./presentation";
import { References } from "./references";
import { Series } from "./series";
import { Loading, ReportError } from "./status";
import { SetupChecklist } from "./setup";
import { PrintSummary, Reconcile } from "./summary";
import { ReportOverview } from "./overview";
import { reportText as t, type ReportMessage } from "./text";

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
        loading={pending}
        onClick={() => void download()}
      >
        <Download size={16} aria-hidden="true" />
        {t("export")}
      </Button>
      {error !== null && <ReportError error={error} fallback="exportFailed" />}
    </>
  );
}

const views = ["summary", "prints", "trends", "records"] as const;
type ReportView = (typeof views)[number];

const viewLabel = {
  summary: "viewSummary",
  prints: "viewPrints",
  trends: "viewTrends",
  records: "viewRecords",
} as const satisfies Record<ReportView, ReportMessage>;

/**
 * The applied report: the period and the report's actions, then the summary
 * that answers what the period cost. Prints, trends and records are the
 * detail behind it, opened from the summary and left with Back, like a lot,
 * so the report never stacks a third row of tabs under the Costs tabs.
 */
function Results({
  filters,
  view,
  onView,
  onChangeDates,
}: {
  filters: ReportFilters;
  view: ReportView;
  onView: (view: ReportView) => void;
  onChangeDates: () => void;
}) {
  const locale = useUiLocale();
  const query = useReportRead(["summary", filters], (signal) => readCostReport(filters, signal));
  const refresh = () => void query.refetch();
  if (query.isPending) return <Loading />;
  if (query.isError)
    return <ReportError error={query.error} fallback="reportFailed" retry={refresh} />;
  const { cut, days, totals } = query.data;
  const dates = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: cut.timezone });
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
          {view !== "summary" && (
            <>
              <Button
                size="sm"
                variant="ghost"
                type="button"
                className="self-center"
                onClick={() => onView("summary")}
              >
                <ArrowLeft className="size-4" aria-hidden />
                {t("backToReport")}
              </Button>
              <h3 className="text-base font-semibold">{t(viewLabel[view])}</h3>
            </>
          )}
          <p
            className={
              view === "summary" ? "text-base font-semibold" : "text-sm text-muted-foreground"
            }
          >
            {t("appliedRange", {
              start: dates.format(new Date(cut.start)),
              // The API ends at the following midnight. Show the inclusive day from the form.
              end: dates.format(Date.parse(cut.end) - 1),
            })}{" "}
            · {cut.currency}
          </p>
          <button
            type="button"
            className="text-sm font-medium text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground focus-visible:outline-ring"
            onClick={onChangeDates}
          >
            {t("changePeriod")}
          </button>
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
            variant="ghost"
            type="button"
            aria-label={t("refresh")}
            title={t("refresh")}
            loading={query.isFetching}
            onClick={refresh}
          >
            <RefreshCw size={16} aria-hidden="true" />
          </Button>
          <Export key={JSON.stringify(cut)} cut={cut} />
        </div>
      </div>
      {days.length === 0 ? (
        <p role="status" className="rounded-lg border p-4 text-sm text-muted-foreground">
          {t("empty")}
        </p>
      ) : (
        <>
          {view === "summary" && (
            <ReportOverview report={query.data} onView={onView} onChangeDates={onChangeDates} />
          )}
          {view === "prints" && (
            <>
              <SetupChecklist
                priced={totals.attempts.cost_coverage}
                measured={totals.attempts.energy.coverage}
                missing={query.data.attempts.map((attempt) => attempt.missing)}
              />
              <PrintSummary totals={totals} currency={cut.currency} />
            </>
          )}
          {view === "trends" && <Series days={days} currency={cut.currency} />}
          {view === "records" && (
            <>
              <References report={query.data} />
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
    start: params.get("from") ?? fallback.start,
    through: params.get("through") ?? fallback.through,
    currency: params.get("currency") ?? fallback.currency,
  };
}

function Workspace({ currency }: { currency: string | null }) {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const applied = draftFrom(params, currency);
  const view = views.find((key) => key === params.get("report")) ?? "summary";
  const [draft, setDraft] = useState(applied);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<ReportMessage | null>(null);
  const [timezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const resolved = resolveFilters(applied, timezone);
  const title = useId();
  const errorId = useId();
  const fields = useId();
  const shownError = error ?? resolved.error ?? null;
  const invalidDates = shownError === "invalidDates" || shownError === "rangeLimit";
  const invalidCurrency = shownError === "invalidCurrency";

  function navigate(change: (next: URLSearchParams) => void) {
    const next = new URLSearchParams(params);
    change(next);
    router.replace(`${path}?${next}`, { resetScroll: false });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = resolveFilters(draft, timezone);
    if (result.error) {
      setError(result.error);
      return;
    }
    setError(null);
    setEditing(false);
    navigate((next) => {
      next.set("from", draft.start);
      next.set("through", draft.through);
      next.set("currency", draft.currency.trim().toUpperCase());
    });
  }

  return (
    <section aria-labelledby={title} className="grid min-w-0 gap-4">
      <h2 className="sr-only" id={title}>
        {t("title")}
      </h2>
      {(editing || resolved.error) && (
        <form
          className="flex flex-wrap items-end gap-3 rounded-lg border bg-card p-4"
          onSubmit={submit}
          noValidate
          aria-describedby={shownError ? errorId : undefined}
        >
          <div className="grid gap-1">
            <label className="text-sm font-medium" htmlFor={`${fields}-start`}>
              {t("start")}
            </label>
            <Input
              id={`${fields}-start`}
              type="date"
              aria-invalid={invalidDates}
              aria-describedby={invalidDates ? errorId : undefined}
              value={draft.start}
              required
              onChange={(e) => setDraft({ ...draft, start: e.target.value })}
            />
          </div>
          <div className="grid gap-1">
            <label className="text-sm font-medium" htmlFor={`${fields}-end`}>
              {t("through")}
            </label>
            <Input
              id={`${fields}-end`}
              type="date"
              aria-invalid={invalidDates}
              aria-describedby={invalidDates ? errorId : undefined}
              value={draft.through}
              required
              onChange={(e) => setDraft({ ...draft, through: e.target.value })}
            />
          </div>
          <div className="grid gap-1">
            <label className="text-sm font-medium" htmlFor={`${fields}-currency`}>
              {t("currency")}
            </label>
            <Input
              id={`${fields}-currency`}
              className="w-24 uppercase"
              aria-invalid={invalidCurrency}
              aria-describedby={invalidCurrency ? errorId : undefined}
              maxLength={3}
              placeholder={uiText("costs.currencyExample")}
              autoComplete="off"
              required
              spellCheck={false}
              value={draft.currency}
              onChange={(e) => setDraft({ ...draft, currency: e.target.value })}
            />
          </div>
          <Button type="submit">{t("apply")}</Button>
          {!resolved.error && (
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setDraft(applied);
                setError(null);
                setEditing(false);
              }}
            >
              {t("cancel")}
            </Button>
          )}
          <p className="basis-full text-xs text-muted-foreground">{t("zone", { timezone })}</p>
          {shownError && (
            <p id={errorId} role="alert" className="basis-full text-sm text-destructive">
              {t(shownError)}
            </p>
          )}
        </form>
      )}
      {resolved.filters && (
        <Results
          key={JSON.stringify(resolved.filters)}
          filters={resolved.filters}
          view={view}
          onView={(next) => navigate((search) => search.set("report", next))}
          onChangeDates={() => {
            setDraft(applied);
            setEditing(true);
          }}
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
