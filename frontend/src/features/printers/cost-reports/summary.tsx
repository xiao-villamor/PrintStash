import { Disclosure } from "../disclosure";
import type { ReactNode } from "react";
import { StatsPanel } from "@/components/statistics/stats-panel";
import type {
  AttemptTotals,
  DeliveredTotals,
  EnergyTotal,
  LedgerTotal,
  ManufacturingTotals,
  ReportTotals,
  TimeCoverage,
} from "@/lib/api/cost-reports";
import { coverageText, valueText } from "./presentation";
import { label, reportText as t, type ReportMessage } from "./text";

export function Metrics({ entries }: { entries: [string, ReactNode][] }) {
  return (
    <dl className="divide-y divide-border text-sm">
      {entries.map(([name, value]) => (
        <div
          key={name}
          className="grid grid-cols-[minmax(0,1fr)_minmax(0,auto)] items-baseline gap-3 py-1.5"
        >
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
  if (Object.keys(values).length === 0) return null;
  return (
    <Disclosure
      className="mt-2"
      triggerClassName="cursor-pointer rounded-sm text-sm focus-visible:outline-ring"
      label={<> {t("byCategory")} </>}
    >
      <Metrics
        entries={Object.entries(values).map(([key, amount]) => [
          label(key),
          valueText(amount, currency),
        ])}
      />
    </Disclosure>
  );
}

function Energy({ energy }: { energy: EnergyTotal }) {
  return (
    <>
      <Metrics
        entries={[
          [t("knownEnergy"), valueText(energy.known_kwh, "kWh")],
          [t("completeEnergy"), valueText(energy.complete_kwh, "kWh")],
          [t("energyCoverage"), coverageText(energy.coverage)],
          [t("pendingReview"), valueText(energy.pending_review)],
          [t("measuredEnergy"), valueText(energy.measured_kwh, "kWh")],
          [t("estimatedEnergy"), valueText(energy.estimated_kwh, "kWh")],
          [t("manualEnergy"), valueText(energy.manual_kwh, "kWh")],
        ]}
      />
      {Object.keys(energy.by_source).length > 0 && (
        <Disclosure
          className="mt-2"
          triggerClassName="cursor-pointer rounded-sm text-sm focus-visible:outline-ring"
          label={<> {t("bySource")} </>}
        >
          <Metrics
            entries={Object.entries(energy.by_source).map(([source, amount]) => [
              label(source),
              valueText(amount, "kWh"),
            ])}
          />
        </Disclosure>
      )}
    </>
  );
}

function Coverage({ name, value }: { name: ReportMessage; value: TimeCoverage }) {
  return (
    <div>
      <h4 className="text-sm font-semibold">{t(name)}</h4>
      <Metrics
        entries={[
          [t("observedSeconds"), valueText(value.observed_seconds, "s")],
          [t("possibleSeconds"), valueText(value.possible_seconds, "s")],
          [t("attemptCoverage"), coverageText(value.attempts)],
        ]}
      />
    </div>
  );
}

function Attempts({ data, currency }: { data: AttemptTotals; currency: string }) {
  return (
    <div className="grid gap-3">
      <Metrics
        entries={[
          [t("attemptCost"), valueText(data.known_cost, currency)],
          [t("costCoverage"), coverageText(data.cost_coverage)],
        ]}
      />
      <div>
        <Energy energy={data.energy} />
      </div>
      <Coverage name="counterCoverage" value={data.counter_coverage} />
      <Coverage name="powerCoverage" value={data.power_coverage} />
    </div>
  );
}

export function Manufacturing({ data, currency }: { data: ManufacturingTotals; currency: string }) {
  return (
    <div className="grid gap-3">
      <div>
        <Metrics
          entries={[
            [t("technicalCost"), valueText(data.technical_cost, currency)],
            [t("lots"), valueText(data.lot_count)],
            [t("produced"), valueText(data.produced_units)],
            [t("accepted"), valueText(data.accepted_units)],
            [t("rejected"), valueText(data.rejected_units)],
            [t("energyPerUnit"), valueText(data.kwh_per_accepted_unit, "kWh")],
          ]}
        />
        <Categories values={data.by_category} currency={currency} />
      </div>
      <div>
        <h3 className="text-sm font-semibold">{t("losses")}</h3>
        <p className="text-xs text-muted-foreground">{t("lossNote")}</p>
        <Metrics
          entries={[
            [t("lossLots"), valueText(data.loss_lot_count)],
            [t("lossLotCost"), valueText(data.loss_lot_cost, currency)],
            [t("lossAttempts"), valueText(data.failed_attempt_count)],
            [t("lossAttemptCost"), valueText(data.failed_attempt_cost, currency)],
          ]}
        />
      </div>
      <div>
        <Energy energy={data.energy} />
      </div>
    </div>
  );
}

export function Delivered({ data, currency }: { data: DeliveredTotals; currency: string }) {
  return (
    <>
      <Metrics
        entries={[
          [t("postedCost"), valueText(data.posted_cost, currency)],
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
        [t("technicalCost"), valueText(data.technical_amount, currency)],
        [t("postedCost"), valueText(data.posted_amount, currency)],
        [t("unknownEntries"), valueText(data.unknown_entries)],
      ]}
    />
  );
}

const outcomes = ["completed", "failed", "cancelled"] as const;

export function ReportSummary({ totals, currency }: { totals: ReportTotals; currency: string }) {
  return (
    <div className="grid items-start gap-4 xl:grid-cols-3">
      <StatsPanel title={t("attempts")} status={t("finishedClock")}>
        <div className="grid gap-3 p-4">
          <Attempts data={totals.attempts} currency={currency} />
          <div className="divide-y divide-border rounded-md border">
            {outcomes.map((outcome) => (
              <Disclosure
                key={outcome}
                className="p-3"
                triggerClassName="cursor-pointer rounded-sm text-sm font-medium focus-visible:outline-ring"
                label={
                  <>
                    {" "}
                    {t(outcome)} ·{" "}
                    {valueText(totals.by_outcome[outcome].cost_coverage.eligible)}{" "}
                  </>
                }
              >
                <div className="pt-3">
                  <Attempts data={totals.by_outcome[outcome]} currency={currency} />
                </div>
              </Disclosure>
            ))}
          </div>
        </div>
      </StatsPanel>
      <StatsPanel title={t("manufacturing")} status={t("closedClock")}>
        <div className="p-4">
          <Manufacturing data={totals.manufacturing} currency={currency} />
        </div>
      </StatsPanel>
      <div className="grid gap-4">
        <StatsPanel title={t("deliveries")} status={t("dispatchClock")}>
          <div className="p-4">
            <p className="text-xs text-muted-foreground">{t("grossNote")}</p>
            <Delivered data={totals.delivered} currency={currency} />
          </div>
        </StatsPanel>
        <StatsPanel title={t("adjustments")} status={t("effectiveClock")}>
          <div className="p-4">
            <Ledger data={totals.adjustments} currency={currency} />
            <Metrics
              entries={[
                [t("returnedUnits"), valueText(totals.returned_units)],
                [t("restockedUnits"), valueText(totals.restocked_units)],
              ]}
            />
          </div>
        </StatsPanel>
        <StatsPanel title={t("periodExpenses")} status={t("effectiveClock")}>
          <div className="p-4">
            <Ledger data={totals.period_expenses} currency={currency} />
          </div>
        </StatsPanel>
      </div>
      {Object.keys(totals.ledger).length > 0 && (
        <div className="xl:col-span-3">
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
        </div>
      )}
    </div>
  );
}
