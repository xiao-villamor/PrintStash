import { uiText } from "@/lib/locale";
import { useQueryClient } from "@tanstack/react-query";
import { Download, RefreshCw } from "lucide-react";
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
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { authorized, ReportAccessContext, useReportAccess, useReportRead } from "./access";
import { defaultDraft, resolveFilters } from "./filters";
import { timestamp } from "./presentation";
import { References } from "./references";
import { Series } from "./series";
import { Loading, ReportError } from "./status";
import { SetupChecklist } from "./setup";
import { ReportSummary } from "./summary";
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

function Results({ filters }: { filters: ReportFilters }) {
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
        <div className="flex flex-wrap gap-x-4 text-sm text-muted-foreground">
          <p>
            {cut.currency} · {t("asOf")}{" "}
            <time dateTime={cut.as_of} title={cut.as_of}>
              {timestamp(cut.as_of, cut.timezone)}
            </time>
          </p>
          <p>
            {t("appliedRange", {
              start: dates.format(new Date(cut.start)),
              // The API ends at the following midnight. Show the inclusive day from the form.
              end: dates.format(Date.parse(cut.end) - 1),
            })}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            type="button"
            loading={query.isFetching}
            onClick={refresh}
          >
            <RefreshCw size={16} aria-hidden="true" />
            {t("refresh")}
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
          <SetupChecklist
            priced={totals.attempts.cost_coverage}
            measured={totals.attempts.energy.coverage}
            missing={query.data.attempts.map((attempt) => attempt.missing)}
          />
          <ReportSummary totals={totals} currency={cut.currency} />
          <Series days={days} currency={cut.currency} />
          <References report={query.data} />
        </>
      )}
    </>
  );
}

function Workspace({ currency }: { currency: string | null }) {
  const [draft, setDraft] = useState(() => defaultDraft(currency));
  const [timezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const [selection, setSelection] = useState<{ filters?: ReportFilters; error?: ReportMessage }>(
    () => ({
      filters: resolveFilters(draft, timezone).filters,
    }),
  );
  const title = useId();
  const errorId = useId();
  const fields = useId();
  const invalidDates = selection.error === "invalidDates" || selection.error === "rangeLimit";
  const invalidCurrency = selection.error === "invalidCurrency";

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSelection(resolveFilters(draft, timezone));
  }

  return (
    <section aria-labelledby={title} className="grid min-w-0 gap-3">
      <header className="flex flex-wrap items-baseline gap-3">
        <h2 className="text-lg font-semibold" id={title}>
          {t("title")}
        </h2>
        <p className="text-sm text-muted-foreground">{t("zone", { timezone })}</p>
      </header>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={submit}
        noValidate
        aria-describedby={selection.error ? errorId : undefined}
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
      </form>
      {selection.error && (
        <p id={errorId} role="alert" className="text-sm text-destructive">
          {t(selection.error)}
        </p>
      )}
      {selection.filters && (
        <Results key={JSON.stringify(selection.filters)} filters={selection.filters} />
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
