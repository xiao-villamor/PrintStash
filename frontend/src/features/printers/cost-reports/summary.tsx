import { formatMoney } from "@/lib/currency";
import { useState, type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { OUTCOME_STYLE } from "@/lib/chart-style";
import { inputClasses } from "@/components/ui/input";
import {
  listedOutcomes,
  type AttemptReport,
  type AttemptTotals,
  type DeliveredTotals,
  type EnergyTotal,
  type ManufacturingTotals,
  type ReportOutcome,
  type ReportTotals,
  type TimeCoverage,
} from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { usePrinters } from "@/lib/queries";
import { coverageText, energyText, energyTotalText, valueText } from "./presentation";
import { label, reportText as t, type ReportMessage } from "./text";

const linkClass = "text-sm font-medium underline underline-offset-4 focus-visible:outline-ring";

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
    entries.push([t("measuredEnergy"), energyTotalText(energy.measured_kwh)]);
  if (energy.estimated_kwh !== null)
    entries.push([t("estimatedEnergy"), energyTotalText(energy.estimated_kwh)]);
  if (energy.manual_kwh !== null)
    entries.push([t("manualEnergy"), energyTotalText(energy.manual_kwh)]);
  if (energy.pending_review) entries.push([t("pendingReview"), valueText(energy.pending_review)]);
  if (!entries.length && !sources.length) return null;
  return (
    <div>
      <Metrics entries={entries} />
      {sources.length > 0 && (
        <p className="text-sm text-muted-foreground">
          {t("bySource")} ·{" "}
          {sources
            .map(([source, amount]) => label(source) + " " + energyTotalText(amount))
            .join(" · ")}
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

function FilamentCost({ completed, currency }: { completed: AttemptTotals; currency: string }) {
  const { material_cost: cost, material_coverage: coverage } = completed;
  return (
    <Headline
      title={uiText("Filament cost")}
      value={cost === null ? null : formatMoney(cost, currency)}
      note={
        coverage.eligible ? coverageText(coverage, "filamentPriced") : uiText("Completed prints")
      }
    />
  );
}

const scopeLabels = {
  in_use: "printersInUse",
  removed: "printersRemoved",
  none: "printersNone",
} satisfies Record<string, ReportMessage>;
const scopes = ["in_use", "removed", "none"] as const;

function PrinterScopes({
  attempts,
  outcomes,
}: {
  attempts: AttemptReport[];
  outcomes: ReportOutcome[];
}) {
  const { data: printers } = usePrinters();
  if (!printers) return null;
  const inUse = new Set(printers.map(({ id }) => id));
  const scopeOf = ({ printer_id: id }: AttemptReport) =>
    id === null ? "none" : inUse.has(id) ? "in_use" : "removed";
  const rows = scopes
    .map((scope) => ({ scope, prints: attempts.filter((item) => scopeOf(item) === scope) }))
    .filter(({ prints }) => prints.length > 0);
  if (!rows.some(({ scope }) => scope === "removed")) return null;
  return (
    <div className="grid gap-2 border-t border-border pt-4">
      <table className="w-full text-right text-sm tabular-nums" aria-label={t("printerScope")}>
        <thead className="text-muted-foreground">
          <tr>
            <th scope="col" className="text-left font-normal">
              {t("printerScope")}
            </th>
            {outcomes.map((state) => (
              <th key={state} scope="col" className="font-normal">
                {t(state)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ scope, prints }) => (
            <tr key={scope}>
              <th scope="row" className="py-1 text-left font-normal">
                {t(scopeLabels[scope])}
              </th>
              {outcomes.map((state) => (
                <td key={state} className="py-1">
                  {formatNumber(prints.filter((item) => item.state === state).length)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-sm text-muted-foreground">{t("printerScopeHelp")}</p>
    </div>
  );
}

function OutcomeTable({ totals, currency }: { totals: ReportTotals; currency: string }) {
  const { attempts, by_outcome } = totals;
  const outcomes = listedOutcomes(totals);
  const count = attempts.cost_coverage.eligible;
  const hasCosts = attempts.known_cost !== null;
  const hasEnergy = attempts.energy.known_kwh !== null;
  const outcomeCell =
    "@max-[32rem]/costs:flex @max-[32rem]/costs:justify-between @max-[32rem]/costs:gap-3";
  const outcomeLabel = "text-start text-muted-foreground @min-[32rem]/costs:hidden";
  return (
    <table className="w-full text-right text-sm tabular-nums">
      <thead className="text-muted-foreground @max-[32rem]/costs:sr-only">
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
            <tr
              key={key}
              className="border-b @max-[32rem]/costs:grid @max-[32rem]/costs:gap-1 @max-[32rem]/costs:py-3"
            >
              <th scope="row" className="text-left font-medium @min-[32rem]/costs:py-3">
                <span
                  className={"me-2 inline-block size-2.5 rounded-full " + OUTCOME_STYLE[key].swatch}
                />
                {t(key)}
              </th>
              <td className={outcomeCell}>
                <span className={outcomeLabel} aria-hidden>
                  {t("attempts")}
                </span>
                <span>
                  {formatNumber(n)}{" "}
                  <span className="text-muted-foreground">
                    ({formatNumber(n / count, { style: "percent" })})
                  </span>
                </span>
              </td>
              {hasCosts && (
                <td className={outcomeCell}>
                  <span className={outcomeLabel} aria-hidden>
                    {t("attemptCost")}
                  </span>
                  {formatMoney(row.known_cost, currency)}
                </td>
              )}
              {hasEnergy && (
                <td className={outcomeCell}>
                  <span className={outcomeLabel} aria-hidden>
                    {t("energy")}
                  </span>
                  {energyTotalText(row.energy.known_kwh)}
                </td>
              )}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function PrintSummary({
  totals,
  attempts: items,
  currency,
}: {
  totals: ReportTotals;
  attempts: AttemptReport[];
  currency: string;
}) {
  const { attempts, by_outcome, manufacturing } = totals;
  const outcomes = listedOutcomes(totals);
  const [choice, setSelected] = useState<"allPrints" | ReportOutcome>("allPrints");
  const selected = outcomes.find((key) => key === choice) ?? "allPrints";
  const scope = selected === "allPrints" ? attempts : by_outcome[selected];
  const { energy, cost_coverage: cost } = attempts;
  const count = cost.eligible;
  const material = manufacturing.by_category.material;
  // Known costs include partial receipts. Dividing by the number of complete receipts would overstate the average.
  const complete = count > 0 && cost.n === count && attempts.known_cost !== null;
  if (!count) return null;
  return (
    <>
      <div className="grid divide-border rounded-lg border bg-card @min-[36rem]/costs:grid-cols-2 @min-[66rem]/costs:grid-flow-col @min-[66rem]/costs:auto-cols-fr @min-[66rem]/costs:grid-cols-none @min-[66rem]/costs:divide-x">
        <FilamentCost completed={by_outcome.completed} currency={currency} />
        <Headline
          title={t("attemptCost")}
          value={attempts.known_cost === null ? null : formatMoney(attempts.known_cost, currency)}
          note={
            <span className="grid gap-0.5">
              <span>{t("totalIncludes")}</span>
              <span>{coverageText(cost, "priced")}</span>
            </span>
          }
        />
        <Headline
          title={t("perPrint")}
          value={complete ? formatMoney(Number(attempts.known_cost) / count, currency) : "—"}
          note={complete ? t("allPrints") : t("fullOnly")}
        />
        <Headline
          title={t("energy")}
          value={energyTotalText(energy.known_kwh)}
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
      <div className="grid gap-4 @min-[60rem]/costs:grid-cols-2">
        <StatsPanel title={t("outcomes")} status={t("finishedClock")}>
          <div className="grid gap-4 p-4">
            <div className="flex h-4 overflow-hidden rounded-full bg-muted" aria-hidden>
              {outcomes.map((key) => (
                <div
                  key={key}
                  className={OUTCOME_STYLE[key].swatch}
                  style={{ width: (by_outcome[key].cost_coverage.eligible / count) * 100 + "%" }}
                />
              ))}
            </div>
            <OutcomeTable totals={totals} currency={currency} />
            <PrinterScopes attempts={items} outcomes={outcomes} />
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
            <div className="grid gap-4 @min-[36rem]/costs:grid-cols-2">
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
        {t("energy")} · {energyTotalText(data.energy.known_kwh)} ·{" "}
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

/**
 * The original ledger, for reconciling against the CSV export: one row per
 * source with how many entries it holds, what was calculated and what was
 * recorded. Each source keeps its own effective date.
 */
export function Reconcile({
  ledger,
  currency,
}: {
  ledger: ReportTotals["ledger"];
  currency: string;
}) {
  const rows = Object.entries(ledger);
  if (rows.length === 0) return null;
  const missing = rows.some(([, data]) => data.unknown_entries > 0);
  const head = "w-0 whitespace-nowrap px-3 pt-3 pb-1.5 text-right font-medium";
  const cell = "w-0 whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums";
  return (
    <StatsPanel title={t("reconcile")}>
      <p className="px-4 pt-3 text-sm text-muted-foreground">{t("ledgerNote")}</p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-muted-foreground">
              <th scope="col" className={`${head} w-auto pl-4 text-left`}>
                {t("ledgerSource")}
              </th>
              <th scope="col" className={head}>
                {t("entries")}
              </th>
              <th scope="col" className={head}>
                {t("technicalCost")}
              </th>
              <th scope="col" className={`${head} ${missing ? "" : "pr-4"}`}>
                {t("postedCost")}
              </th>
              {missing && (
                <th scope="col" className={`${head} pr-4`}>
                  {t("missingAmounts")}
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {rows.map(([kind, data]) => (
              <tr key={kind} className="border-t">
                <th scope="row" className="py-2 pl-4 text-left font-medium">
                  {label(kind)}
                </th>
                <td className={cell}>{valueText(data.entry_count)}</td>
                <td className={cell}>{formatMoney(data.technical_amount, currency)}</td>
                <td className={`${cell} ${missing ? "" : "pr-4"} text-muted-foreground`}>
                  {data.posted_amount === null
                    ? t("notRecorded")
                    : formatMoney(data.posted_amount, currency)}
                </td>
                {missing && <td className={`${cell} pr-4`}>{valueText(data.unknown_entries)}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </StatsPanel>
  );
}
