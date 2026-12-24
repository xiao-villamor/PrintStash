import { useChartEntrance } from "@/lib/use-chart-entrance";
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

import { Figure } from "@/components/statistics/figure";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import {
  COST_REPORT_MAX_DAYS,
  readCostReport,
  type CostReport,
  type TimeCoverage,
} from "@/lib/api/cost-reports";
import { COST_REPORT_METRICS, type CostReportPanel } from "@/lib/api/dashboards";
import { onAuthChange } from "@/lib/auth";
import { useAuth } from "@/lib/auth-context";
import { costDashboardText as t, costMetricClock, costMetricLabel } from "@/lib/dashboard-panels";
import { costReportFilters } from "@/lib/dashboard-scope";
import { OUTCOME_STYLE } from "@/lib/chart-style";
import { formatMoney } from "@/lib/currency";
import { ApiError } from "@/lib/errors";
import { formatEnergy } from "@/lib/electricity";
import { formatDuration, formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { cn } from "@/lib/utils";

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

/** One line of a cost panel; an amount the report could not settle reads as a quiet dash. */
interface CostRow {
  label: string;
  amount: string | null;
}

/** What a cost panel reads when nothing in the window carries the metric, and where to add it. */
interface CostEmpty {
  text: string;
  action?: { label: string; href: string };
}

interface CostReading {
  label: string;
  amount: string | null;
  /** A line under the reading, such as how many attempts it covers. */
  caption?: string | null;
  rows: CostRow[];
  empty: CostEmpty | null;
}

const outcomes = ["completed", "failed", "cancelled"] as const;
const costsView = (view: "lots" | "shipments" | "expenses") => `/statistics?tab=costs&view=${view}`;

function energyAmount(amount: string | null) {
  return amount === null ? null : formatEnergy(amount);
}

/** Two report decimals added, or whichever is known; null when neither is. */
function addAmounts(a: string | null, b: string | null) {
  if (a === null) return b;
  if (b === null) return a;
  return String(Number(a) + Number(b));
}

function costReading(
  metric: CostReportPanel["metric"],
  { cut, totals }: Pick<CostReport, "cut" | "totals">,
): CostReading {
  const money = (amount: string | null) =>
    amount === null ? null : formatMoney(amount, cut.currency);
  switch (metric) {
    case "attempt_energy": {
      const { energy } = totals.attempts;
      const sources = [
        [t("costDashboards.measuredEnergy"), energy.measured_kwh],
        [t("costDashboards.estimatedEnergy"), energy.estimated_kwh],
        [t("costDashboards.manualEnergy"), energy.manual_kwh],
      ] as const;
      const known = sources.filter(([, amount]) => amount !== null);
      return {
        label: t("costDashboards.knownEnergy"),
        amount: energyAmount(energy.known_kwh),
        caption: energy.coverage.eligible
          ? t("costDashboards.withEnergy", {
              n: formatNumber(energy.coverage.n),
              total: formatNumber(energy.coverage.eligible),
            })
          : null,
        // One source is the whole subtotal; the split only says something with two.
        rows:
          known.length > 1
            ? known.map(([label, amount]) => ({ label, amount: energyAmount(amount) }))
            : [],
        empty: !energy.coverage.eligible
          ? { text: t("costDashboards.noAttempts") }
          : energy.known_kwh === null
            ? {
                text: t("costDashboards.noEnergy"),
                action: { label: t("costDashboards.powerSetup"), href: "/printers" },
              }
            : null,
      };
    }
    case "manufacturing": {
      const made = totals.manufacturing;
      return {
        label: t("costDashboards.technicalCost"),
        amount: money(made.technical_cost),
        rows: [
          { label: t("costDashboards.lots"), amount: formatNumber(made.lot_count) },
          {
            label: t("costDashboards.accepted"),
            amount: formatNumber(Number(made.accepted_units)),
          },
          { label: t("costDashboards.perUnit"), amount: energyAmount(made.kwh_per_accepted_unit) },
        ],
        empty: made.lot_count
          ? null
          : {
              text: t("costDashboards.noLots"),
              action: { label: t("costDashboards.openLots"), href: costsView("lots") },
            },
      };
    }
    case "loss": {
      const made = totals.manufacturing;
      return {
        label: t("costDashboards.lost"),
        amount: money(addAmounts(made.loss_lot_cost, made.failed_attempt_cost)),
        rows: [
          {
            label: `${t("costDashboards.lossLots")} (${formatNumber(made.loss_lot_count)})`,
            amount: money(made.loss_lot_cost),
          },
          {
            label: `${t("costDashboards.lossAttempts")} (${formatNumber(made.failed_attempt_count)})`,
            amount: money(made.failed_attempt_cost),
          },
        ],
        empty:
          made.loss_lot_count || made.failed_attempt_count
            ? null
            : { text: t("costDashboards.noLosses") },
      };
    }
    case "delivery": {
      const sent = totals.delivered;
      return {
        label: t("costDashboards.postedCost"),
        amount: money(sent.posted_cost),
        rows: [
          { label: t("costDashboards.shipments"), amount: formatNumber(sent.shipments) },
          { label: t("costDashboards.deliveredUnits"), amount: formatNumber(Number(sent.units)) },
        ],
        empty: sent.shipments
          ? null
          : {
              text: t("costDashboards.noShipments"),
              action: { label: t("costDashboards.openShipments"), href: costsView("shipments") },
            },
      };
    }
    case "period_expenses": {
      const { period_expenses: expenses, adjustments } = totals;
      return {
        label: t("costDashboards.technicalCost"),
        amount: money(expenses.technical_amount),
        rows: [
          { label: t("costDashboards.adjustments"), amount: money(adjustments.posted_amount) },
          ...(expenses.unknown_entries
            ? [
                {
                  label: t("costDashboards.unknownEntries"),
                  amount: formatNumber(expenses.unknown_entries),
                },
              ]
            : []),
        ],
        empty:
          expenses.entry_count || adjustments.entry_count
            ? null
            : {
                text: t("costDashboards.noExpenses"),
                action: { label: t("costDashboards.openExpenses"), href: costsView("expenses") },
              },
      };
    }
  }
}

function CostRows({ rows }: { rows: CostRow[] }) {
  if (!rows.length) return null;
  return (
    <dl className="divide-y divide-border text-sm">
      {rows.map((row) => (
        <div key={row.label} className="flex items-baseline justify-between gap-3 py-2">
          <dt className="min-w-0 text-muted-foreground wrap-anywhere">{row.label}</dt>
          <dd className="min-w-0 text-end font-medium tabular-nums wrap-anywhere">
            {row.amount ?? <span className="text-muted-foreground">—</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** Share of the hours a meter could have watched that it did, as a bar. */
function CoverageMeter({ label, coverage }: { label: string; coverage: TimeCoverage }) {
  const observed = coverage.observed_seconds === null ? null : Number(coverage.observed_seconds);
  const possible = coverage.possible_seconds === null ? null : Number(coverage.possible_seconds);
  if (possible === null || !possible) return null;
  const share = observed === null ? null : observed / possible;
  return (
    <div className="grid min-w-0 gap-1.5 text-sm">
      <div className="flex items-baseline justify-between gap-2">
        <span className="min-w-0 truncate text-muted-foreground">{label}</span>
        <span className="font-medium tabular-nums">
          {share === null
            ? "—"
            : formatNumber(share, { style: "percent", maximumFractionDigits: 0 })}
        </span>
      </div>
      <MeasureBar fraction={share} />
      <span className="text-xs text-muted-foreground tabular-nums">
        {t("costDashboards.ofHours", {
          observed: observed === null ? "—" : formatDuration(Math.round(observed)),
          possible: formatDuration(Math.round(possible)),
        })}
      </span>
    </div>
  );
}

/**
 * Where the energy went: one bar split by attempt outcome, its key with each
 * outcome's energy and share, then how much of the print time the meters saw.
 */
function EnergySplit({ totals }: { totals: CostReport["totals"] }) {
  const entrance = useChartEntrance("chart-grow");
  const parts = outcomes.map((outcome) => {
    const kwh = totals.by_outcome[outcome].energy.known_kwh;
    return { outcome, kwh, amount: kwh === null ? 0 : Number(kwh) };
  });
  const sum = parts.reduce((total, part) => total + part.amount, 0);
  const { energy, counter_coverage, power_coverage } = totals.attempts;
  return (
    <div className="grid gap-4">
      {sum > 0 && (
        <div className="grid gap-2">
          <div
            aria-hidden
            className={cn(
              "flex h-2.5 origin-left gap-0.5 overflow-hidden rounded-full rtl:origin-right",
              entrance.className,
            )}
            onAnimationEnd={entrance.onAnimationEnd}
          >
            {parts
              .filter((part) => part.amount > 0)
              .map((part) => (
                <span
                  key={part.outcome}
                  className={cn(
                    "h-full first:rounded-s-full last:rounded-e-full",
                    OUTCOME_STYLE[part.outcome].swatch,
                  )}
                  style={{ width: `${(part.amount / sum) * 100}%` }}
                />
              ))}
          </div>
          <dl className="grid gap-1 text-sm">
            {parts.map((part) => (
              <div key={part.outcome} className="flex items-baseline gap-2">
                <dt className="flex min-w-0 flex-1 items-center gap-2 text-muted-foreground">
                  <span
                    aria-hidden
                    className={cn(
                      "size-2.5 shrink-0 rounded-sm",
                      OUTCOME_STYLE[part.outcome].swatch,
                    )}
                  />
                  <span className="truncate">{t(`costDashboards.${part.outcome}`)}</span>
                </dt>
                <dd className="font-medium tabular-nums">
                  {part.kwh === null ? (
                    <span className="text-muted-foreground">—</span>
                  ) : (
                    formatEnergy(part.kwh)
                  )}
                </dd>
                <dd className="w-10 text-end text-xs text-muted-foreground tabular-nums">
                  {formatNumber(part.amount / sum, { style: "percent", maximumFractionDigits: 0 })}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <CoverageMeter label={t("costDashboards.counterCoverage")} coverage={counter_coverage} />
        <CoverageMeter label={t("costDashboards.powerCoverage")} coverage={power_coverage} />
      </div>
      {energy.pending_review > 0 && (
        <p className="text-sm text-muted-foreground">
          {t("costDashboards.pendingCount", { count: formatNumber(energy.pending_review) })}
        </p>
      )}
    </div>
  );
}

function reportDates({ start, end, as_of, timezone }: CostReport["cut"], locale: string) {
  try {
    const day = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: timezone });
    const moment = new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: timezone,
    });
    return {
      range: day.formatRange(new Date(start), new Date(end)),
      updated: moment.format(new Date(as_of)),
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
        const { cut, totals } = await readCostReport(costReportFilters(panel, new Date()), signal);
        return { cut, totals };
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

  const { cut } = query.data;
  const dates = reportDates(cut, locale);
  const reading = costReading(panel.metric, query.data);
  const clock = `${costMetricClock(panel.metric)} · ${dates.range}`;
  return (
    <div className="flex flex-1 flex-col gap-4">
      {reading.empty ? (
        <div className="flex flex-1 flex-col items-start justify-center gap-2 py-2">
          <p role="status" className="text-sm text-foreground">
            {reading.empty.text}
          </p>
          <p className="text-xs text-muted-foreground">{clock}</p>
          {reading.empty.action && (
            <Link
              href={reading.empty.action.href}
              className="text-sm font-medium underline underline-offset-4 focus-visible:outline-ring"
            >
              {reading.empty.action.label}
            </Link>
          )}
        </div>
      ) : (
        <>
          <Figure
            label={reading.label}
            shown={reading.amount}
            note={reading.caption ? `${reading.caption} · ${clock}` : clock}
          />
          {panel.metric === "attempt_energy" && <EnergySplit totals={query.data.totals} />}
          <CostRows rows={reading.rows} />
        </>
      )}
      <div className="mt-auto flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <time dateTime={cut.as_of} title={cut.as_of}>
          {t("costDashboards.asOf", { date: dates.updated })}
        </time>
        <div className="flex items-center gap-1">
          <Link
            href="/statistics?tab=costs&view=reports"
            className="rounded-sm px-1 font-medium text-foreground underline-offset-4 hover:underline"
          >
            {t("costDashboards.detail")}
          </Link>
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="size-7"
            aria-label={t("costDashboards.refresh")}
            title={t("costDashboards.refresh")}
            loading={query.isFetching}
            onClick={refresh}
          >
            <RefreshCw aria-hidden className="size-3.5" />
          </Button>
        </div>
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
