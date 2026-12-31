import { Modal } from "@/components/ui/modal";
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { listReceiptRevisions, readAttemptReceipt } from "@/lib/api/attempt-receipts";
import { readCostLot } from "@/lib/api/cost-lots";
import {
  readReportPeriod,
  type AttemptReference,
  type AttemptReport,
  type CostReport,
} from "@/lib/api/cost-reports";
import { listShipmentHistory } from "@/lib/api/shipments";
import { ApiError } from "@/lib/errors";
import { materialReviewNotice } from "../attempts/material-review";
import { creditLineName } from "../shipments/presentation";
import { kwhFromMilliwattHours } from "@/lib/electricity";
import { exactMoneyTitle, formatMinorMoney, formatMoney } from "@/lib/currency";
import { matchesRecordGap, type RecordGap } from "./setup-steps";
import { formatNumber } from "@/lib/format";
import { timestamp, energyText, valueText } from "./presentation";
import { useReportRead } from "./access";
import { Loading, ReportError } from "./status";
import { Categories, Delivered, Manufacturing, Metrics } from "./summary";
import { reportText as t, type ReportMessage } from "./text";

/** A ledger amount at its currency's precision, with the stored decimal as a title. */
function money(value: string | null | undefined, currency: string | null | undefined) {
  return (
    <span title={exactMoneyTitle(value, currency ?? null)}>
      {formatMoney(value, currency ?? null)}
    </span>
  );
}

const lotWorkspace = "/statistics?tab=costs&view=lots";
const shipmentWorkspace = "/statistics?tab=costs&view=shipments";
const linkClass =
  "w-fit rounded-sm text-sm underline underline-offset-2 focus-visible:outline-ring";

function DateStamp({ value, zone }: { value: string; zone: string }) {
  return (
    <time dateTime={value} title={value}>
      {timestamp(value, zone)}
    </time>
  );
}

function PagedList<T>({
  items,
  id,
  render,
}: {
  items: T[];
  id: (item: T) => string | number;
  render: (item: T) => ReactNode;
}) {
  const size = 25;
  const [offset, setOffset] = useState(0);
  const position = Math.min(offset, Math.max(0, Math.ceil(items.length / size) - 1) * size);
  const end = Math.min(position + size, items.length);
  const list = useRef<HTMLUListElement>(null);
  const paginating = useRef(false);
  function showPage(next: number) {
    paginating.current = true;
    setOffset(next);
  }
  useLayoutEffect(() => {
    // Only an explicit page change moves the reader, never a data refresh.
    if (!paginating.current) return;
    paginating.current = false;
    const target =
      list.current?.querySelector<HTMLButtonElement>("li:first-child button") ?? list.current;
    target?.focus({ preventScroll: true });
    list.current?.scrollIntoView?.({ block: "start" });
  }, [position]);
  if (!items.length) return <p className="text-sm text-muted-foreground">{t("noReferences")}</p>;
  return (
    <div className="grid gap-3">
      <ul ref={list} tabIndex={-1} className="scroll-mt-3 divide-y divide-border rounded-md border">
        {items.slice(position, end).map((item) => (
          <li key={id(item)}>{render(item)}</li>
        ))}
      </ul>
      {items.length > size && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            type="button"
            disabled={position === 0}
            onClick={() => showPage(position - size)}
          >
            {t("previous")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            type="button"
            disabled={end === items.length}
            onClick={() => showPage(end)}
          >
            {t("next")}
          </Button>
          <p role="status" className="text-sm text-muted-foreground">
            {t("referencePage", { first: position + 1, last: end, count: items.length })}
          </p>
        </div>
      )}
    </div>
  );
}

function RecordDetail({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="ghost"
        type="button"
        className="h-auto w-full flex-wrap justify-between gap-x-4 gap-y-1 py-3 text-left whitespace-normal"
        onClick={() => setOpen(true)}
      >
        <span className="min-w-0 flex-[1_1_12rem] wrap-anywhere">{title}</span>
        <span className="shrink-0 text-muted-foreground">{t("view")}</span>
      </Button>
      {open && (
        <Modal open onClose={() => setOpen(false)} title={title}>
          <div className="grid gap-3">{children}</div>
        </Modal>
      )}
    </>
  );
}

function DetailRead<T>({
  queryKey,
  read,
  absent = "missingRevision",
  children,
}: {
  queryKey: readonly unknown[];
  read: (signal: AbortSignal) => Promise<T | null>;
  absent?: ReportMessage;
  children: (value: T) => ReactNode;
}) {
  const query = useReportRead(queryKey, read);
  if (query.isPending) return <Loading />;
  if (query.isError)
    return (
      <ReportError error={query.error} fallback="detailFailed" retry={() => void query.refetch()} />
    );
  if (query.data === null)
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t(absent)}
      </p>
    );
  return children(query.data);
}

function MaterialReview({ message }: { message: string | undefined }) {
  return message ? <p className="text-sm text-muted-foreground">{message}</p> : null;
}

async function currentReceipt(id: number, signal: AbortSignal) {
  try {
    return await readAttemptReceipt(id, signal);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

function AttemptDetail({
  attempt,
  historical,
}: {
  attempt: AttemptReference;
  historical: boolean;
}) {
  const { attempt_id: id, receipt_id: receipt, receipt_version: version } = attempt;
  return (
    <DetailRead
      queryKey={["attempt", id, historical ? { receipt, version } : "current"]}
      absent={historical ? undefined : "receiptGone"}
      read={async (signal) => {
        if (!historical) return currentReceipt(id, signal);
        if (receipt === null || version === null) return null;
        // The descending cursor is exclusive and uses receipt IDs, not versions.
        const { items } = await listReceiptRevisions(receipt, receipt + 1, signal);
        return (
          items.find(
            (item) =>
              item.receipt_id === receipt && item.version === version && item.attempt_id === id,
          ) ?? null
        );
      }}
    >
      {(value) => (
        <>
          <Metrics
            entries={[
              [t("state"), t(value.state)],
              [t("receiptCost"), money(value.total, value.currency)],
              [t("material"), money(value.breakdown.material ?? null, value.currency)],
              [
                t(value.breakdown.combined_machine ? "combined_machine" : "machine"),
                money(value.breakdown.machine ?? null, value.currency),
              ],
              ...(value.breakdown.combined_machine
                ? []
                : [
                    [
                      t("electricity"),
                      money(value.breakdown.electricity ?? null, value.currency),
                    ] satisfies [string, ReactNode],
                  ]),
              [
                t("energySource"),
                value.energy.source === null ? t("noEnergy") : t(value.energy.source),
              ],
              [
                t("receiptEnergy"),
                energyText(
                  value.energy.energy_mwh === null
                    ? null
                    : kwhFromMilliwattHours(value.energy.energy_mwh),
                ),
              ],
            ]}
          />
          {(value.breakdown.lines?.length ?? 0) > 0 && (
            <ul className="divide-y divide-border text-sm">
              {value.breakdown.lines?.map((line, index) => (
                <li className="flex flex-wrap justify-between gap-2 py-1" key={index}>
                  <span className="wrap-anywhere">{line.label}</span>
                  <span className="tabular-nums">{money(line.total, value.currency)}</span>
                </li>
              ))}
            </ul>
          )}
          {value.estimated && (
            <p className="text-sm text-muted-foreground">{t("estimatedReceipt")}</p>
          )}
          <MaterialReview message={materialReviewNotice(value.missing)?.message} />
          {value.reason && <p className="text-sm wrap-anywhere">{value.reason}</p>}
        </>
      )}
    </DetailRead>
  );
}

function AttemptAtCut({ value }: { value: AttemptReport }) {
  const currency = value.currency ?? undefined;
  const materialReview = materialReviewNotice(value.missing);
  return (
    <>
      <Metrics
        entries={[
          [t("state"), t(value.state)],
          [t("attemptCost"), money(value.known_cost, currency)],
          [t("completeCost"), money(value.complete_cost, currency)],
          [t("receiptEnergy"), energyText(value.energy_kwh)],
          [t("energySource"), value.energy_source ? t(value.energy_source) : t("noEnergy")],
          [t("counterCoverage"), valueText(value.counter_seconds, "s")],
          [t("powerCoverage"), valueText(value.power_seconds, "s")],
          [t("possibleSeconds"), valueText(value.possible_seconds, "s")],
        ]}
      />
      {value.energy_requires_review && (
        <p className="text-sm text-muted-foreground">{t("energyNeedsReview")}</p>
      )}
      {value.energy_estimated && (
        <p className="text-sm text-muted-foreground">{t("estimatedEnergy")}</p>
      )}
      {value.estimated_cost && (
        <p className="text-sm text-muted-foreground">{t("estimatedReceipt")}</p>
      )}
      {value.missing.some((code) => code !== materialReview?.code) && (
        <p className="text-sm text-muted-foreground">{t("missingInputs")}</p>
      )}
      <MaterialReview message={materialReview?.message} />
    </>
  );
}

function AttemptReceipts({ attempt }: { attempt: AttemptReference | AttemptReport }) {
  const deleted = "finished_at" in attempt && attempt.job_id === null;
  const recorded = attempt.receipt_id !== null && attempt.receipt_version !== null;
  if (deleted && !recorded)
    return <p className="text-sm text-muted-foreground">{t("receiptGone")}</p>;
  return (
    <>
      {recorded ? (
        <RecordDetail title={t("receiptAtCut")}>
          <AttemptDetail attempt={attempt} historical />
        </RecordDetail>
      ) : (
        <p className="text-sm text-muted-foreground">{t("noReceiptAtCut")}</p>
      )}
      <RecordDetail title={t("currentReceipt")}>
        <AttemptDetail attempt={attempt} historical={false} />
      </RecordDetail>
      {deleted && <p className="text-sm text-muted-foreground">{t("receiptKept")}</p>}
    </>
  );
}

function Attempts({ items, zone }: { items: (AttemptReference | AttemptReport)[]; zone?: string }) {
  return (
    <PagedList
      items={items}
      id={(item) => item.attempt_id}
      render={(attempt) => (
        <RecordDetail
          title={
            t("attemptRef", {
              id: attempt.attempt_id,
              job: attempt.job_id ?? attempt.historical_job_id,
            }) +
            (zone && "finished_at" in attempt ? " · " + timestamp(attempt.finished_at, zone) : "")
          }
        >
          {"finished_at" in attempt && <AttemptAtCut value={attempt} />}
          <AttemptReceipts attempt={attempt} />
        </RecordDetail>
      )}
    />
  );
}

function LotDetail({ id, version }: { id: number; version: number }) {
  return (
    <DetailRead
      queryKey={["lot", id, version]}
      read={async (signal) => {
        const { receipt } = await readCostLot(id, signal);
        // The frozen preview version is the version immediately before close.
        return receipt?.version === version - 1 ? receipt : null;
      }}
    >
      {(receipt) => (
        <>
          <p className="font-medium wrap-anywhere">{receipt.reference}</p>
          <Metrics
            entries={[
              [t("technicalCost"), money(receipt.total, receipt.currency)],
              [
                t("postedMinor"),
                receipt.posted_minor_units === null
                  ? "—"
                  : formatMinorMoney(
                      receipt.posted_minor_units,
                      receipt.currency,
                      receipt.currency_exponent,
                    ),
              ],
              [t("costPerUnit"), money(receipt.cost_per_unit, receipt.currency)],
            ]}
          />
          {(
            [
              ["lot", receipt.lot_lines],
              ["piece", receipt.piece_lines],
            ] as const
          ).map(
            ([kind, lines]) =>
              lines.length > 0 && (
                <section key={kind}>
                  <h4 className="text-sm font-semibold">{t(kind)}</h4>
                  <ul className="text-sm">
                    {lines.map(({ line, amount }, index) => (
                      <li key={index} className="flex flex-wrap justify-between gap-2 py-1">
                        <span className="wrap-anywhere">{line.label}</span>
                        <span className="tabular-nums">{money(amount, receipt.currency)}</span>
                      </li>
                    ))}
                  </ul>
                </section>
              ),
          )}
        </>
      )}
    </DetailRead>
  );
}

function PositionRanges({
  positions,
}: {
  positions: { lot_id: number; start: number; end: number }[];
}) {
  return (
    <PagedList
      items={positions}
      id={({ lot_id, start, end }) => `${lot_id}:${start}:${end}`}
      render={({ lot_id, start, end }) => (
        <p className="p-2 text-sm tabular-nums">
          {t("positionRange", { id: lot_id, start, last: end - 1 })}
        </p>
      )}
    />
  );
}

function ShipmentDetail({
  id,
  revision,
  kind,
}: {
  id: number;
  revision: number;
  kind: "dispatch" | "credit" | "return";
}) {
  return (
    <DetailRead
      queryKey={["shipment", id, revision, kind]}
      read={async (signal) => {
        // Shipment history advances by version, so start just before this revision.
        const { items } = await listShipmentHistory(id, revision - 1, signal);
        return (
          items.find(
            (item) => item.id === id && item.version === revision && item.change.operation === kind,
          ) ?? null
        );
      }}
    >
      {(value) => (
        <>
          {value.reference && <p className="font-medium wrap-anywhere">{value.reference}</p>}
          {value.change.reason && <p className="text-sm wrap-anywhere">{value.change.reason}</p>}
          {value.change.adjustment?.kind === "credit" && (
            <Metrics
              entries={value.change.adjustment.credits.map(({ line_id, allocation }) => [
                value.receipt ? creditLineName(value.receipt.allocation, line_id) : t("creditLine"),
                formatMinorMoney(
                  allocation.minor_units,
                  value.currency,
                  value.receipt?.allocation.currency_exponent,
                ),
              ])}
            />
          )}
          {value.change.adjustment?.kind === "return" && (
            <>
              <h4 className="text-sm font-semibold">{t("returnedUnits")}</h4>
              <PositionRanges positions={value.change.adjustment.returned} />
              {value.change.adjustment.restocked.length > 0 && (
                <>
                  <h4 className="text-sm font-semibold">{t("restockedUnits")}</h4>
                  <PositionRanges positions={value.change.adjustment.restocked} />
                </>
              )}
            </>
          )}
          {kind === "dispatch" && value.receipt && (
            <Metrics
              entries={[
                [
                  t("postedMinor"),
                  formatMinorMoney(
                    value.receipt.allocation.total_minor_units,
                    value.currency,
                    value.receipt.allocation.currency_exponent,
                  ),
                ],
                [
                  t("manufacturingMinor"),
                  formatMinorMoney(
                    value.receipt.allocation.manufacturing.minor_units,
                    value.currency,
                    value.receipt.allocation.currency_exponent,
                  ),
                ],
              ]}
            />
          )}
          {kind === "dispatch" && value.receipt && value.receipt.allocation.lines.length > 0 && (
            <ul className="divide-y divide-border text-sm">
              {value.receipt.allocation.lines.map(({ line_id, line, amount }) => (
                <li className="flex flex-wrap justify-between gap-2 py-1" key={line_id}>
                  <span className="wrap-anywhere">{line.label}</span>
                  <span className="tabular-nums">{money(amount, value.currency)}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </DetailRead>
  );
}

function PeriodDetail({ id, zone }: { id: number; zone: string }) {
  return (
    <DetailRead queryKey={["period", id]} read={(signal) => readReportPeriod(id, signal)}>
      {(value) => (
        <>
          <p className="font-medium wrap-anywhere">{value.reference}</p>
          <Metrics
            entries={[
              [t("start"), <DateStamp key="start" value={value.starts_at} zone={zone} />],
              [t("endsAt"), <DateStamp key="end" value={value.ends_at} zone={zone} />],
              [t("technicalCost"), money(value.total, value.currency)],
            ]}
          />
          <ul className="divide-y divide-border text-sm">
            {value.lines.map(({ position, expense, amount }) => (
              <li className="flex flex-wrap justify-between gap-2 py-1" key={position}>
                <span className="wrap-anywhere">{expense.line.label}</span>
                <span className="tabular-nums">{money(amount, value.currency)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </DetailRead>
  );
}

const groups = ["attempts", "lots", "shipments", "adjustments", "periods"] as const;
type ReferenceGroup = (typeof groups)[number];

function Records({ group, report }: { group: ReferenceGroup; report: CostReport }) {
  const { currency, timezone: zone } = report.cut;
  switch (group) {
    case "attempts":
      return <Attempts items={report.attempts} zone={zone} />;
    case "lots":
      return (
        <PagedList
          items={report.lots}
          id={(item) => item.lot_id}
          render={(item) => (
            <RecordDetail
              title={t("lotRef", { id: item.lot_id }) + " · " + timestamp(item.closed_at, zone)}
            >
              <Manufacturing data={item.totals} currency={currency} />
              <RecordDetail title={t("lotReceipt")}>
                <LotDetail id={item.lot_id} version={item.receipt_version} />
              </RecordDetail>
              <RecordDetail title={t("lotAttempts")}>
                <Attempts items={item.attempts} />
              </RecordDetail>
            </RecordDetail>
          )}
        />
      );
    case "shipments":
      return (
        <PagedList
          items={report.shipments}
          id={(item) => item.shipment_id}
          render={(item) => (
            <RecordDetail
              title={
                t("shipmentRef", { id: item.shipment_id }) +
                " · " +
                timestamp(item.dispatched_at, zone)
              }
            >
              <Delivered data={item.totals} currency={currency} />
              <RecordDetail title={t("dispatchReceipt")}>
                <ShipmentDetail
                  id={item.shipment_id}
                  revision={item.dispatch_version}
                  kind="dispatch"
                />
              </RecordDetail>
              <RecordDetail title={t("deliveredByLot")}>
                <PagedList
                  items={item.lots}
                  id={(lot) => lot.lot_id}
                  render={(lot) => (
                    <RecordDetail title={t("lotRef", { id: lot.lot_id })}>
                      <Metrics
                        entries={[
                          [t("deliveredUnits"), valueText(lot.units)],
                          [t("postedCost"), money(lot.posted_cost, currency)],
                        ]}
                      />
                      <Categories values={lot.by_category} currency={currency} />
                      <RecordDetail title={t("lotReceipt")}>
                        <LotDetail id={lot.lot_id} version={lot.receipt_version} />
                      </RecordDetail>
                      <a className={linkClass} href={lotWorkspace}>
                        {t("openLots")}
                      </a>
                    </RecordDetail>
                  )}
                />
              </RecordDetail>
            </RecordDetail>
          )}
        />
      );
    case "adjustments":
      return (
        <PagedList
          items={report.adjustments}
          id={(item) => `${item.shipment_id}:${item.revision}`}
          render={(item) => (
            <RecordDetail
              title={[
                t(item.kind),
                t("shipmentRef", { id: item.shipment_id }),
                timestamp(item.effective_at, zone),
              ].join(" · ")}
            >
              <Metrics
                entries={
                  item.kind === "credit"
                    ? [[t("postedCost"), money(item.posted_amount, currency)]]
                    : [
                        [t("returnedUnits"), valueText(item.returned_units)],
                        [t("restockedUnits"), valueText(item.restocked_units)],
                      ]
                }
              />
              <RecordDetail title={t("adjustmentReceipt")}>
                <ShipmentDetail id={item.shipment_id} revision={item.revision} kind={item.kind} />
              </RecordDetail>
            </RecordDetail>
          )}
        />
      );
    case "periods":
      return (
        <PagedList
          items={report.periods}
          id={(item) => item.period_id}
          render={(item) => (
            <RecordDetail
              title={[
                t("periodRef", { id: item.period_id }),
                timestamp(item.effective_at, zone),
                formatMoney(item.technical_amount, currency),
              ].join(" · ")}
            >
              <PeriodDetail id={item.period_id} zone={zone} />
            </RecordDetail>
          )}
        />
      );
  }
}

export function References({
  report,
  gap,
  onClear,
}: {
  report: CostReport;
  gap: RecordGap | null;
  onClear: () => void;
}) {
  const selector = useId();
  const [group, setGroup] = useState<ReferenceGroup>("attempts");
  if (gap) {
    const affected = report.attempts.filter((attempt) => matchesRecordGap(attempt.missing, gap));
    return (
      <StatsPanel title={t("attempts")}>
        <div className="grid gap-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <p>
              {t(gap === "review" ? "setup.review" : "setup.other", {
                count: formatNumber(affected.length),
              })}
            </p>
            <Button type="button" variant="outline" size="sm" onClick={onClear}>
              {t("allPrints")}
            </Button>
          </div>
          <Attempts items={affected} zone={report.cut.timezone} />
        </div>
      </StatsPanel>
    );
  }
  return (
    <StatsPanel title={t("references")}>
      <div className="grid gap-3 p-4">
        <div className="grid gap-1">
          <label htmlFor={selector} className="text-field font-medium">
            {t("referenceType")}
          </label>
          <select
            id={selector}
            className={`${inputClasses} w-full max-w-sm`}
            value={group}
            onChange={(event) => {
              const selected = groups.find((item) => item === event.target.value);
              if (selected) setGroup(selected);
            }}
          >
            {groups.map((item) => (
              <option key={item} value={item}>
                {t(item)} ({report[item].length})
              </option>
            ))}
          </select>
        </div>
        {group === "lots" && (
          <a className={linkClass} href={lotWorkspace}>
            {t("openLots")}
          </a>
        )}
        {(group === "shipments" || group === "adjustments") && (
          <a className={linkClass} href={shipmentWorkspace}>
            {t("openShipments")}
          </a>
        )}
        <Records key={group} group={group} report={report} />
      </div>
    </StatsPanel>
  );
}
