import { formatMoney } from "@/lib/currency";
import { useState, type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { OUTCOME_STYLE } from "@/lib/chart-style";
import { inputClasses } from "@/components/ui/input";
import type {
  DeliveredTotals,
  EnergyTotal,
  LedgerTotal,
  ManufacturingTotals,
  ReportTotals,
  TimeCoverage,
} from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { coverageText, energyText, valueText } from "./presentation";
import { label, reportText as t, type ReportMessage } from "./text";

const linkClass = "text-sm font-medium underline underline-offset-4 focus-visible:outline-ring";
const outcomes = ["completed", "failed", "cancelled"] as const;
const colors = {
  completed: OUTCOME_STYLE.completed.swatch,
  failed: OUTCOME_STYLE.failed.swatch,
  cancelled: OUTCOME_STYLE.cancelled.swatch,
};

export function Metrics({ entries }: { entries: [string, ReactNode][] }) {
  return (
    <dl className="divide-y divide-border text-sm">
      {entries.map(([name, value]) => (
        <div key={name} className="flex items-baseline justify-between gap-3 py-2">
          <dt className="text-muted-foreground wrap-anywhere">{name}</dt>
          <dd className="text-right font-medium wrap-anywhere tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Categories({
  values,
  currency,
}: {
  values: Record<string, string>;
  currency: string;
}) {
  if (!Object.keys(values).length) return null;
  return (
    <div>
      <h3 className="text-sm font-semibold">{t("byCategory")}</h3>
      <Metrics
        entries={Object.entries(values).map(([key, amount]) => [
          label(key),
          formatMoney(amount, currency),
        ])}
      />
    </div>
  );
}

function Energy({ energy }: { energy: EnergyTotal }) {
  const sources = Object.entries(energy.by_source);
  const entries: [string, string][] = [];
  if (energy.measured_kwh !== null)
    entries.push([t("measuredEnergy"), energyText(energy.measured_kwh)]);
  if (energy.estimated_kwh !== null)
    entries.push([t("estimatedEnergy"), energyText(energy.estimated_kwh)]);
  if (energy.manual_kwh !== null) entries.push([t("manualEnergy"), energyText(energy.manual_kwh)]);
  if (energy.pending_review) entries.push([t("pendingReview"), valueText(energy.pending_review)]);
  if (!entries.length && !sources.length) return null;
  return (
    <div>
      <Metrics entries={entries} />
      {sources.length > 0 && (
        <p className="text-sm text-muted-foreground">
          {t("bySource")} ·{" "}
          {sources.map(([source, amount]) => label(source) + " " + energyText(amount)).join(" · ")}
        </p>
      )}
    </div>
  );
}

function Meter({ name, value }: { name: ReportMessage; value: TimeCoverage }) {
  if (value.possible_seconds === null) return null;
  const observed = value.observed_seconds;
  const ratio =
    observed === null || Number(value.possible_seconds) === 0
      ? null
      : Number(observed) / Number(value.possible_seconds);
  return (
    <div className="grid gap-1.5 text-sm">
      <div className="flex flex-wrap justify-between gap-2">
        <span>{t(name)}</span>
        <span className="tabular-nums">
          {valueText(observed, "s")} / {valueText(value.possible_seconds, "s")}
          {ratio !== null &&
            " · " + formatNumber(ratio, { style: "percent", maximumFractionDigits: 1 })}
        </span>
      </div>
      {ratio !== null && <MeasureBar fraction={ratio} />}
      <span className="text-muted-foreground">
        {t("attemptCoverage")} · {coverageText(value.attempts)}
      </span>
    </div>
  );
}

/** One headline figure of the report, drawn like every other Statistics figure. */
function Headline({
  title,
  value,
  note,
}: {
  title: string;
  value: string | null;
  note: ReactNode;
}) {
  return (
    <div className="min-w-0 p-4 wrap-anywhere">
      <Figure label={title} shown={value === "—" ? null : value} note={note} />
    </div>
  );
}

function PrintSummary({ totals, currency }: { totals: ReportTotals; currency: string }) {
  const { attempts, by_outcome, manufacturing } = totals;
  const [selected, setSelected] = useState<"allPrints" | (typeof outcomes)[number]>("allPrints");
  const scope = selected === "allPrints" ? attempts : by_outcome[selected];
  const { energy, cost_coverage: cost } = attempts;
  const count = cost.eligible;
  const material = manufacturing.by_category.material;
  // Known costs include partial receipts. Dividing by the number of complete receipts would overstate the average.
  const complete = count > 0 && cost.n === count && attempts.known_cost !== null;
  if (!count) return null;
  const hasCosts = attempts.known_cost !== null;
  const hasEnergy = energy.known_kwh !== null;
  return (
    <>
      <div className="grid divide-border rounded-lg border bg-card sm:grid-cols-2 xl:grid-flow-col xl:auto-cols-fr xl:grid-cols-none xl:divide-x">
        <Headline
          title={t("attemptCost")}
          value={attempts.known_cost === null ? null : formatMoney(attempts.known_cost, currency)}
          note={coverageText(cost, "priced")}
        />
        <Headline
          title={t("perPrint")}
          value={complete ? formatMoney(Number(attempts.known_cost) / count, currency) : "—"}
          note={complete ? t("allPrints") : t("fullOnly")}
        />
        <Headline
          title={t("energy")}
          value={energyText(energy.known_kwh)}
          note={coverageText(energy.coverage, "recorded")}
        />
        <Headline title={t("attempts")} value={valueText(count)} note={t("finishedClock")} />
        {material !== undefined && (
          <Headline
            title={t("materialCost")}
            value={formatMoney(material, currency)}
            note={t("closedClock")}
          />
        )}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <StatsPanel title={t("outcomes")} status={t("finishedClock")}>
          <div className="grid gap-4 p-4">
            <div className="flex h-4 overflow-hidden rounded-full bg-muted" aria-hidden>
              {outcomes.map((key) => (
                <div
                  key={key}
                  className={colors[key]}
                  style={{ width: (by_outcome[key].cost_coverage.eligible / count) * 100 + "%" }}
                />
              ))}
            </div>
            <table className="w-full text-right text-sm tabular-nums">
              <thead className="text-muted-foreground">
                <tr>
                  <th scope="col" className="text-left font-normal">
                    {t("outcome")}
                  </th>
                  <th scope="col" className="font-normal">
                    {t("attempts")}
                  </th>
                  {hasCosts && (
                    <th scope="col" className="font-normal">
                      {t("attemptCost")}
                    </th>
                  )}
                  {hasEnergy && (
                    <th scope="col" className="font-normal">
                      {t("energy")}
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {outcomes.map((key) => {
                  const row = by_outcome[key];
                  const n = row.cost_coverage.eligible;
                  return (
                    <tr key={key} className="border-b">
                      <th scope="row" className="py-3 text-left font-medium">
                        <span
                          className={"me-2 inline-block size-2.5 rounded-full " + colors[key]}
                        />
                        {t(key)}
                      </th>
                      <td>
                        {formatNumber(n)}{" "}
                        <span className="text-muted-foreground">
                          ({formatNumber(n / count, { style: "percent" })})
                        </span>
                      </td>
                      {hasCosts && <td>{formatMoney(row.known_cost, currency)}</td>}
                      {hasEnergy && <td>{energyText(row.energy.known_kwh)}</td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!complete && (
              <Link className={linkClass} href="/profiles?tab=printers">
                {t("pricingHelp")}
              </Link>
            )}
          </div>
        </StatsPanel>
        <StatsPanel
          title={t("energy")}
          status={
            <select
              className={inputClasses}
              aria-label={t("outcome")}
              value={selected}
              onChange={(event) =>
                setSelected(outcomes.find((key) => key === event.target.value) ?? "allPrints")
              }
            >
              <option value="allPrints">{t("allPrints")}</option>
              {outcomes.map((key) => (
                <option key={key} value={key}>
                  {t(key)}
                </option>
              ))}
            </select>
          }
        >
          <div className="grid gap-4 p-4">
            {selected !== "allPrints" && (
              <p className="text-sm">
                {coverageText(scope.cost_coverage, "priced")} ·{" "}
                {coverageText(scope.energy.coverage, "recorded")}
              </p>
            )}
            {scope.energy.known_kwh === null && (
              <p className="text-sm text-muted-foreground">{t("noEnergy")}</p>
            )}
            <Energy energy={scope.energy} />
            <div className="grid gap-4 sm:grid-cols-2">
              <Meter name="counterCoverage" value={scope.counter_coverage} />
              <Meter name="powerCoverage" value={scope.power_coverage} />
            </div>
            {scope.energy.coverage.n < scope.energy.coverage.eligible && (
              <Link href="/printers" className={linkClass}>
                {t("powerHelp")}
              </Link>
            )}
          </div>
        </StatsPanel>
      </div>
    </>
  );
}

export function Manufacturing({ data, currency }: { data: ManufacturingTotals; currency: string }) {
  return (
    <div className="grid gap-3">
      <Metrics
        entries={[
          [t("technicalCost"), formatMoney(data.technical_cost, currency)],
          [t("lots"), valueText(data.lot_count)],
          [t("produced"), valueText(data.produced_units)],
          [t("accepted"), valueText(data.accepted_units)],
          [t("rejected"), valueText(data.rejected_units)],
          [
            t("costPerUnit"),
            Number(data.accepted_units) > 0 && data.technical_cost !== null
              ? formatMoney(Number(data.technical_cost) / Number(data.accepted_units), currency)
              : "—",
          ],
          [t("energyPerUnit"), energyText(data.kwh_per_accepted_unit)],
        ]}
      />
      <Categories values={data.by_category} currency={currency} />
      {(data.loss_lot_count > 0 || data.failed_attempt_count > 0) && (
        <div>
          <h3 className="text-sm font-semibold">{t("losses")}</h3>
          <p className="text-sm text-muted-foreground">{t("lossNote")}</p>
          <Metrics
            entries={[
              [
                t("lossLots") + " · " + valueText(data.loss_lot_count),
                formatMoney(data.loss_lot_cost, currency),
              ],
              [
                t("lossAttempts") + " · " + valueText(data.failed_attempt_count),
                formatMoney(data.failed_attempt_cost, currency),
              ],
            ]}
          />
        </div>
      )}
      <p className="text-sm">
        {t("energy")} · {energyText(data.energy.known_kwh)} ·{" "}
        {coverageText(data.energy.coverage, "recorded")}
      </p>
      <Energy energy={data.energy} />
    </div>
  );
}

export function Delivered({ data, currency }: { data: DeliveredTotals; currency: string }) {
  return (
    <>
      <Metrics
        entries={[
          [t("postedCost"), formatMoney(data.posted_cost, currency)],
          [t("shipments"), valueText(data.shipments)],
          [t("deliveredUnits"), valueText(data.units)],
        ]}
      />
      <Categories values={data.by_category} currency={currency} />
    </>
  );
}

function Ledger({ data, currency }: { data: LedgerTotal; currency: string }) {
  return (
    <Metrics
      entries={[
        [t("entries"), valueText(data.entry_count)],
        [t("technicalCost"), formatMoney(data.technical_amount, currency)],
        [t("postedCost"), formatMoney(data.posted_amount, currency)],
        [t("unknownEntries"), valueText(data.unknown_entries)],
      ]}
    />
  );
}

/** Whether the report holds any lot, shipment, expense, adjustment or return. */
function sells(totals: ReportTotals) {
  return (
    totals.manufacturing.lot_count > 0 ||
    totals.delivered.shipments > 0 ||
    totals.period_expenses.entry_count > 0 ||
    totals.adjustments.entry_count > 0 ||
    Number(totals.returned_units) > 0 ||
    Number(totals.restocked_units) > 0
  );
}

/**
 * Lots, shipments and period expenses matter only to someone who sells prints:
 * while none exist they are one quiet row of optional next steps, not three
 * empty panels that read as missing setup.
 */
function SellerSetup() {
  return (
    <section
      aria-label={t("sellers.title")}
      className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-dashed px-4 py-3"
    >
      <div className="min-w-0 flex-1">
        <h2 className="text-sm font-semibold">{t("sellers.title")}</h2>
        <p className="text-sm text-muted-foreground">{t("sellers.note")}</p>
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        <Link className={linkClass} href="/statistics?tab=costs&view=lots">
          {t("noLots")}
        </Link>
        <Link className={linkClass} href="/statistics?tab=costs&view=shipments">
          {t("noDelivery")}
        </Link>
        <Link className={linkClass} href="/statistics?tab=costs&view=expenses">
          {t("noExpenses")}
        </Link>
      </div>
    </section>
  );
}

export function ReportSummary({ totals, currency }: { totals: ReportTotals; currency: string }) {
  const { manufacturing, delivered, adjustments, period_expenses: expenses } = totals;
  return (
    <>
      <PrintSummary totals={totals} currency={currency} />
      {!sells(totals) ? (
        <SellerSetup />
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-3">
          <StatsPanel title={t("manufacturing")} status={t("closedClock")}>
            <div className="p-4">
              {manufacturing.lot_count ? (
                <Manufacturing data={manufacturing} currency={currency} />
              ) : (
                <Link className={linkClass} href="/statistics?tab=costs&view=lots">
                  {t("noLots")}
                </Link>
              )}
            </div>
          </StatsPanel>
          <div className="grid gap-4">
            <StatsPanel title={t("deliveries")} status={t("dispatchClock")}>
              <div className="p-4">
                {delivered.shipments ? (
                  <>
                    <p className="text-sm text-muted-foreground">{t("grossNote")}</p>
                    <Delivered data={delivered} currency={currency} />
                  </>
                ) : (
                  <Link className={linkClass} href="/statistics?tab=costs&view=shipments">
                    {t("noDelivery")}
                  </Link>
                )}
              </div>
            </StatsPanel>
            {(adjustments.entry_count > 0 ||
              Number(totals.returned_units) > 0 ||
              Number(totals.restocked_units) > 0) && (
              <StatsPanel title={t("adjustments")} status={t("effectiveClock")}>
                <div className="p-4">
                  <Ledger data={adjustments} currency={currency} />
                  <Metrics
                    entries={[
                      [t("returnedUnits"), valueText(totals.returned_units)],
                      [t("restockedUnits"), valueText(totals.restocked_units)],
                    ]}
                  />
                </div>
              </StatsPanel>
            )}
          </div>
          <StatsPanel title={t("periodExpenses")} status={t("effectiveClock")}>
            <div className="p-4">
              {expenses.entry_count ? (
                <Ledger data={expenses} currency={currency} />
              ) : (
                <Link className={linkClass} href="/statistics?tab=costs&view=expenses">
                  {t("noExpenses")}
                </Link>
              )}
            </div>
          </StatsPanel>
        </div>
      )}
      {Object.keys(totals.ledger).length > 0 && (
        <StatsPanel title={t("ledger")}>
          <div className="p-4">
            <p className="mb-2 text-sm text-muted-foreground">{t("ledgerNote")}</p>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {Object.entries(totals.ledger).map(([kind, data]) => (
                <section key={kind} className="rounded-md border p-3">
                  <h3 className="text-sm font-semibold">{label(kind)}</h3>
                  <Ledger data={data} currency={currency} />
                </section>
              ))}
            </div>
          </div>
        </StatsPanel>
      )}
    </>
  );
}
