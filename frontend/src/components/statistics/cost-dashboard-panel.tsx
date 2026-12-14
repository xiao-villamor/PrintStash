import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import {
  COST_REPORT_MAX_DAYS,
  readCostReport,
  type CostReport,
  type CountCoverage,
  type TimeCoverage,
} from "@/lib/api/cost-reports";
import { COST_REPORT_METRICS, type CostReportPanel } from "@/lib/api/dashboards";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { costDashboardText as t, costMetricClock, costMetricLabel } from "@/lib/dashboard-panels";
import { costReportFilters } from "@/lib/dashboard-scope";
import { ApiError } from "@/lib/errors";
import { formatEnergy } from "@/lib/electricity";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";

interface Allowed {
  status: "allowed";
  key: readonly ["cost-dashboard-reports", string];
  deny: () => void;
}

const Access = createContext<Allowed | { status: "loading" | "denied" }>({ status: "denied" });

function AuthorizedGrid({ scope, children }: { scope: string; children: ReactNode }) {
  const client = useQueryClient();
  const [key] = useState(() => ["cost-dashboard-reports", scope] as const);
  const [denied, setDenied] = useState(false);
  useLayoutEffect(() => () => client.removeQueries({ queryKey: key }), [client, key]);

  return (
    <Access.Provider
      value={
        denied
          ? { status: "denied" }
          : {
              status: "allowed",
              key,
              deny() {
                // A denial invalidates every result under this grid's administrative scope.
                setDenied(true);
                client.removeQueries({ queryKey: key });
              },
            }
      }
    >
      {children}
    </Access.Provider>
  );
}

export function CostDashboardAccess({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  const instance = useId();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (loading || !user?.is_superuser) {
    return (
      <Access.Provider value={{ status: loading ? "loading" : "denied" }}>
        {children}
      </Access.Provider>
    );
  }
  const scope = `${instance}:${user.id}:${session}`;
  return (
    <AuthorizedGrid key={scope} scope={scope}>
      {children}
    </AuthorizedGrid>
  );
}

function value(amount: string | null, unit: string) {
  // The report sends decimal text. Preserve precision, sign and zero when adding the unit.
  return amount === null ? t("costDashboards.unknown") : `${amount} ${unit}`;
}

/** Energy in the app's one electricity format, wherever a report shows it. */
function energyAmount(amount: string | null) {
  return amount === null ? t("costDashboards.unknown") : formatEnergy(amount);
}

function coverage({ n, eligible }: CountCoverage) {
  return `${formatNumber(n)}/${formatNumber(eligible)}`;
}

function timeCoverage({ observed_seconds, possible_seconds, attempts }: TimeCoverage) {
  return `${value(observed_seconds, "s")} / ${value(possible_seconds, "s")} · ${coverage(attempts)}`;
}

function readings(
  metric: CostReportPanel["metric"],
  { cut, totals }: Pick<CostReport, "cut" | "totals">,
) {
  const { currency } = cut;
  switch (metric) {
    case "attempt_energy": {
      const { energy, counter_coverage, power_coverage } = totals.attempts;
      return [
        [t("costDashboards.knownEnergy"), energyAmount(energy.known_kwh)],
        [t("costDashboards.measuredEnergy"), energyAmount(energy.measured_kwh)],
        [t("costDashboards.estimatedEnergy"), energyAmount(energy.estimated_kwh)],
        [t("costDashboards.manualEnergy"), energyAmount(energy.manual_kwh)],
        [t("costDashboards.coverage"), coverage(energy.coverage)],
        [t("costDashboards.counterCoverage"), timeCoverage(counter_coverage)],
        [t("costDashboards.powerCoverage"), timeCoverage(power_coverage)],
        [t("costDashboards.pending"), formatNumber(energy.pending_review)],
        ...(["completed", "failed", "cancelled"] as const).map((outcome) => [
          t(`costDashboards.${outcome}`),
          energyAmount(totals.by_outcome[outcome].energy.known_kwh),
        ]),
      ];
    }
    case "manufacturing":
      return [
        [t("costDashboards.technicalCost"), value(totals.manufacturing.technical_cost, currency)],
        [t("costDashboards.accepted"), totals.manufacturing.accepted_units],
        [t("costDashboards.perUnit"), energyAmount(totals.manufacturing.kwh_per_accepted_unit)],
      ];
    case "loss":
      return [
        [
          `${t("costDashboards.lossLots")} (${formatNumber(totals.manufacturing.loss_lot_count)})`,
          value(totals.manufacturing.loss_lot_cost, currency),
        ],
        [
          `${t("costDashboards.lossAttempts")} (${formatNumber(totals.manufacturing.failed_attempt_count)})`,
          value(totals.manufacturing.failed_attempt_cost, currency),
        ],
      ];
    case "delivery":
      return [
        [t("costDashboards.postedCost"), value(totals.delivered.posted_cost, currency)],
        [t("costDashboards.shipments"), formatNumber(totals.delivered.shipments)],
        [t("costDashboards.deliveredUnits"), totals.delivered.units],
      ];
    case "period_expenses":
      return [
        [
          t("costDashboards.technicalCost"),
          value(totals.period_expenses.technical_amount, currency),
        ],
        [t("costDashboards.adjustments"), value(totals.adjustments.posted_amount, currency)],
        [t("costDashboards.unknownEntries"), formatNumber(totals.period_expenses.unknown_entries)],
      ];
  }
}

function reportDates({ start, end, as_of, timezone }: CostReport["cut"], locale: string) {
  try {
    const format = new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: timezone,
    });
    return {
      range: format.formatRange(new Date(start), new Date(end)),
      updated: format.format(new Date(as_of)),
    };
  } catch {
    // The server timezone database can contain zones absent from this browser.
    return { range: `${start} – ${end}`, updated: as_of };
  }
}

function ReportResults({ panel, access }: { panel: CostReportPanel; access: Allowed }) {
  const locale = useUiLocale();
  const query = useQuery({
    // The rolling bounds are resolved at each read. Matching panels share one response.
    queryKey: [...access.key, panel.days, panel.currency, panel.timezone],
    queryFn: async ({ signal }) => {
      try {
        const { cut, totals, days } = await readCostReport(
          costReportFilters(panel, new Date()),
          signal,
        );
        return { cut, totals, hasData: days.length > 0 };
      } catch (error) {
        if (
          !signal.aborted &&
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403)
        ) {
          access.deny();
        }
        throw error;
      }
    },
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const refresh = () => void query.refetch();

  if (query.isPending) return <p role="status">{uiText("Loading…")}</p>;
  if (query.isError) {
    const capacity = query.error instanceof ApiError && query.error.status === 413;
    return (
      <ErrorState
        message={capacity ? t("costDashboards.tooLarge") : uiText("dashboards.panelFailed")}
        retryLabel={uiText("Retry")}
        onRetry={capacity ? undefined : refresh}
      />
    );
  }

  const { cut, hasData } = query.data;
  const dates = reportDates(cut, locale);
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">
        {t("costDashboards.scope")} · {costMetricClock(panel.metric)} · {dates.range}
      </p>
      {!hasData ? (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("No data for this period")}
        </p>
      ) : (
        <dl className="divide-y divide-border text-sm">
          {readings(panel.metric, query.data).map(([label, amount]) => (
            <div key={label} className="flex items-baseline justify-between gap-3 py-1.5">
              <dt className="min-w-0 text-muted-foreground wrap-anywhere">{label}</dt>
              <dd className="min-w-0 text-right font-medium tabular-nums wrap-anywhere">
                {amount}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <p className="text-xs text-muted-foreground">
        <time dateTime={cut.as_of} title={cut.as_of}>
          {t("costDashboards.asOf", { date: dates.updated })}
        </time>
      </p>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          href="/statistics?tab=costs&view=reports"
          className="text-sm font-medium underline-offset-4 hover:underline"
        >
          {t("costDashboards.detail")}
        </Link>
        <Button
          type="button"
          size="xs"
          variant="outline"
          loading={query.isFetching}
          onClick={refresh}
        >
          <RefreshCw aria-hidden className="size-3.5" />
          {t("costDashboards.refresh")}
        </Button>
      </div>
    </div>
  );
}

export function CostDashboardPanel({ panel }: { panel: CostReportPanel }) {
  const access = useContext(Access);
  if (access.status === "loading") return <p role="status">{uiText("Loading…")}</p>;
  if (access.status !== "allowed")
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("dashboards.adminOnly")}
      </p>
    );
  return <ReportResults panel={panel} access={access} />;
}

function resolveTimezone(timezone: string) {
  // Intl may also accept numeric offsets, whereas the API accepts IANA names.
  if (!/^[A-Za-z][A-Za-z0-9_+/-]*$/.test(timezone)) return null;
  try {
    return new Intl.DateTimeFormat("en", { timeZone: timezone }).resolvedOptions().timeZone;
  } catch {
    return null;
  }
}

export function CostDashboardEditor({
  panel,
  onSave,
}: {
  panel: CostReportPanel;
  onSave: (panel: CostReportPanel) => void;
}) {
  const [metric, setMetric] = useState(panel.metric);
  const [days, setDays] = useState(String(panel.days));
  const [currency, setCurrency] = useState(panel.currency);
  const [timezone, setTimezone] = useState(panel.timezone);
  const [invalidZone, setInvalidZone] = useState(false);
  const zoneError = useId();
  return (
    <form
      className="grid gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        const zone = timezone === panel.timezone ? timezone : resolveTimezone(timezone.trim());
        if (!zone) {
          setInvalidZone(true);
          return;
        }
        onSave({
          ...panel,
          metric,
          days: Number(days),
          currency: currency.toUpperCase(),
          timezone: zone,
        });
      }}
    >
      <div className="grid grid-cols-2 gap-3">
        <label className="col-span-2 grid gap-1 text-sm">
          {t("costDashboards.metric")}
          <select
            className={inputClasses}
            value={metric}
            onChange={(event) => {
              const chosen = COST_REPORT_METRICS.find((item) => item === event.target.value);
              if (chosen) setMetric(chosen);
            }}
          >
            {COST_REPORT_METRICS.map((item) => (
              <option key={item} value={item}>
                {costMetricLabel(item)}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          {t("costDashboards.days")}
          <Input
            type="number"
            min={1}
            max={COST_REPORT_MAX_DAYS}
            required
            value={days}
            onChange={(event) => setDays(event.target.value)}
          />
        </label>
        <label className="grid gap-1 text-sm">
          {t("costDashboards.currency")}
          <Input
            className="uppercase"
            required
            maxLength={3}
            pattern="[A-Za-z]{3}"
            autoComplete="off"
            spellCheck={false}
            value={currency}
            onChange={(event) => setCurrency(event.target.value)}
          />
        </label>
        <label className="col-span-2 grid gap-1 text-sm">
          {t("costDashboards.timezone")}
          <Input
            required
            maxLength={128}
            autoComplete="off"
            spellCheck={false}
            aria-invalid={invalidZone}
            aria-describedby={invalidZone ? zoneError : undefined}
            value={timezone}
            onChange={(event) => {
              setTimezone(event.target.value);
              setInvalidZone(false);
            }}
          />
        </label>
      </div>
      {invalidZone && (
        <p role="alert" id={zoneError} className="text-sm text-destructive">
          {t("costDashboards.invalidTimezone")}
        </p>
      )}
      <Button type="submit" size="sm" className="justify-self-start">
        {uiText("Save")}
      </Button>
    </form>
  );
}
