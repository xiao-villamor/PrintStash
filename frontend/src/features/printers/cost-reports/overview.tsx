import { useState, type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { RankingList } from "@/components/statistics/ranking-list";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Button } from "@/components/ui/button";
import { Chip } from "@/components/ui/chip";
import type { CostReport } from "@/lib/api/cost-reports";
import { formatMoney } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { useSearchParams } from "@/lib/navigation";
import { cn } from "@/lib/utils";
import { Money } from "../cost-lots/presentation";
import { useReportLots } from "./access";
import { coverageText } from "./presentation";
import { label, reportText as t } from "./text";

const linkClass =
  "font-medium text-foreground underline decoration-border underline-offset-4 hover:decoration-foreground focus-visible:outline-ring";
const head = "w-0 whitespace-nowrap px-3 pt-3 pb-1.5 text-right font-medium";
const figure = "w-0 whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums";
const CATEGORIES_SHOWN = 3;

function Headline({
  label,
  shown,
  note,
}: {
  label: string;
  shown: string | null;
  note: ReactNode;
}) {
  return (
    <div className="min-w-0 p-4 wrap-anywhere">
      <Figure label={label} shown={shown} note={note} />
    </div>
  );
}

/** A decimal string over a count, for display only; the stored decimals stay exact. */
function perPiece(cost: string | null, accepted: string) {
  const pieces = Number(accepted);
  return cost === null || pieces <= 0 ? null : String(Number(cost) / pieces);
}

/**
 * What the period produced, read the way a seller asks it: what the closed
 * lots cost, what one accepted piece cost on average, and how many of those
 * pieces are still free to sell today. Then the lots themselves, where the
 * money went, and what else happened in the period, each on its own clock.
 */
export function ReportOverview({
  report,
  onView,
  onChangeDates,
}: {
  report: CostReport;
  onView: (view: "prints" | "trends" | "records") => void;
  onChangeDates: () => void;
}) {
  const { cut, totals, lots } = report;
  const { manufacturing, delivered, adjustments } = totals;
  const currency = cut.currency;
  const params = useSearchParams();
  const reads = useReportLots(lots.map((lot) => lot.lot_id));
  // The lot opens with the report's period and view still in the URL, so the
  // Reports tab comes back to the same report.
  const lotHref = (id: number) => {
    const next = new URLSearchParams(params);
    next.set("view", "lots");
    next.set("lot", String(id));
    return `/statistics?${next}`;
  };
  const live = new Map(
    reads.flatMap((read) => (read.data ? [[read.data.id, read.data] as const] : [])),
  );
  const readsSettled = reads.every((read) => !read.isPending);
  const readsFailed = reads.some((read) => read.isError);
  const ready =
    readsSettled && !readsFailed
      ? lots.reduce((sum, lot) => sum + (live.get(lot.lot_id)?.available_units ?? 0), 0)
      : null;
  const average = perPiece(manufacturing.technical_cost, manufacturing.accepted_units);
  const rows = [...lots].sort(
    (a, b) => Number(b.totals.technical_cost ?? 0) - Number(a.totals.technical_cost ?? 0),
  );
  const losses = lots.filter((lot) => Number(lot.totals.accepted_units) === 0);
  const [firstLoss] = losses;
  const lossName = (id: number) => live.get(id)?.reference ?? t("lotRef", { id });

  return (
    <div className="grid gap-4">
      {manufacturing.lot_count === 0 ? (
        <section className="grid gap-2 rounded-lg border bg-card p-4 text-sm">
          <p className="font-medium">{t("noLotsClosed", { currency })}</p>
          <p className="flex flex-wrap gap-x-4 gap-y-1">
            <button type="button" className={linkClass} onClick={onChangeDates}>
              {t("changePeriod")}
            </button>
            <Link className={linkClass} href="/statistics?tab=costs&view=lots">
              {t("allLots")}
            </Link>
          </p>
        </section>
      ) : (
        <>
          <div className="grid divide-border rounded-lg border bg-card sm:grid-cols-3 sm:divide-x">
            <Headline
              label={t("closedCost")}
              shown={
                manufacturing.technical_cost === null
                  ? null
                  : formatMoney(manufacturing.technical_cost, currency)
              }
              note={t("closedCostNote", { count: manufacturing.lot_count })}
            />
            <Headline
              label={t("averagePiece")}
              shown={average === null ? null : formatMoney(average, currency)}
              note={t(manufacturing.loss_lot_count > 0 ? "averageNoteLoss" : "averageNote", {
                accepted: formatNumber(Number(manufacturing.accepted_units)),
                produced: formatNumber(Number(manufacturing.produced_units)),
              })}
            />
            <Headline
              label={t("readyNow")}
              shown={ready === null ? null : formatNumber(ready)}
              note={
                readsFailed ? (
                  <Link className={linkClass} href="/statistics?tab=costs&view=lots">
                    {t("readyUnknown")}
                  </Link>
                ) : readsSettled ? (
                  t("readyNote")
                ) : (
                  t("readyChecking")
                )
              }
            />
          </div>

          <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_26rem]">
            <StatsPanel
              title={t("lotsTitle")}
              status={
                <Link className={linkClass} href="/statistics?tab=costs&view=lots">
                  {t("allLots")}
                </Link>
              }
            >
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-xs text-muted-foreground">
                      <th scope="col" className={cn(head, "w-auto pl-4 text-left")}>
                        {t("colLot")}
                      </th>
                      <th scope="col" className={head}>
                        {t("colPerPiece")}
                      </th>
                      <th scope="col" className={head}>
                        {t("colReady")}
                      </th>
                      <th scope="col" className={head}>
                        {t("colAccepted")}
                      </th>
                      <th scope="col" className={cn(head, "pr-4")}>
                        {t("colCost")}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((lot) => {
                      const now = live.get(lot.lot_id);
                      const loss = Number(lot.totals.accepted_units) === 0;
                      return (
                        <tr key={lot.lot_id} className="border-t hover:bg-muted/50">
                          <th scope="row" className="max-w-0 min-w-48 py-2.5 pr-3 pl-4 text-left">
                            <span className="flex min-w-0 items-center gap-2">
                              <Link
                                href={lotHref(lot.lot_id)}
                                className="truncate font-medium hover:underline"
                              >
                                {now?.reference ?? t("lotRef", { id: lot.lot_id })}
                              </Link>
                              {loss && <Chip tone="destructive">{t("lossTag")}</Chip>}
                            </span>
                          </th>
                          <td className={cn(figure, "font-semibold")}>
                            {loss ? (
                              <span className="font-sans text-xs font-normal text-muted-foreground">
                                {t("noAccepted")}
                              </span>
                            ) : (
                              <Money
                                value={perPiece(
                                  lot.totals.technical_cost,
                                  lot.totals.accepted_units,
                                )}
                                currency={currency}
                              />
                            )}
                          </td>
                          <td className={figure}>
                            {now?.available_units == null ? "" : formatNumber(now.available_units)}
                          </td>
                          <td className={figure}>
                            {formatNumber(Number(lot.totals.accepted_units))}
                            <span className="text-xs text-muted-foreground">
                              {" "}
                              / {formatNumber(Number(lot.totals.produced_units))}
                            </span>
                          </td>
                          <td className={cn(figure, "pr-4")}>
                            <Money value={lot.totals.technical_cost} currency={currency} />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </StatsPanel>

            <CostCategories
              values={manufacturing.by_category}
              currency={currency}
              loss={
                firstLoss === undefined || manufacturing.loss_lot_cost === null
                  ? null
                  : losses.length === 1
                    ? t("lossIncludedOne", {
                        name: lossName(firstLoss.lot_id),
                        amount: formatMoney(manufacturing.loss_lot_cost, currency),
                      })
                    : t("lossIncludedMany", {
                        count: losses.length,
                        amount: formatMoney(manufacturing.loss_lot_cost, currency),
                      })
              }
            />
          </div>
        </>
      )}

      <section
        aria-label={t("alsoTitle")}
        className="grid gap-1 rounded-lg border bg-card px-4 py-3 text-sm"
      >
        <h3 className="text-xs font-medium text-muted-foreground">{t("alsoTitle")}</h3>
        <ul className="grid gap-1.5">
          <li className="flex flex-wrap items-baseline gap-x-3">
            <span>
              {t("printsLine", {
                amount: formatMoney(totals.attempts.known_cost, currency),
                coverage: coverageText(totals.attempts.cost_coverage, "priced"),
              })}
            </span>
            <button type="button" className={linkClass} onClick={() => onView("prints")}>
              {t("reviewPrints")}
            </button>
          </li>
          {delivered.shipments > 0 && (
            <li className="flex flex-wrap items-baseline gap-x-3">
              <span>
                {t("shipmentsLine", {
                  count: delivered.shipments,
                  pieces: t("piecesCount", { count: Number(delivered.units) }),
                  amount: formatMoney(delivered.posted_cost, currency),
                })}
                {delivered.by_category.manufacturing !== undefined &&
                  " " +
                    t("shipmentsIncludes", {
                      amount: formatMoney(delivered.by_category.manufacturing, currency),
                    })}
              </span>
              <Link className={linkClass} href="/statistics?tab=costs&view=shipments">
                {t("viewShipments")}
              </Link>
            </li>
          )}
          {adjustments.entry_count > 0 && (
            <li className="flex flex-wrap items-baseline gap-x-3">
              <span>
                {t("adjustmentsLine", {
                  count: adjustments.entry_count,
                  amount: formatMoney(
                    adjustments.posted_amount ?? adjustments.technical_amount,
                    currency,
                  ),
                })}
              </span>
            </li>
          )}
          <li className="flex flex-wrap items-baseline gap-x-3">
            <span>{t("detailLine")}</span>
            <button type="button" className={linkClass} onClick={() => onView("trends")}>
              {t("seeTrends")}
            </button>
            <button type="button" className={linkClass} onClick={() => onView("records")}>
              {t("openRecords")}
            </button>
          </li>
          {report.periods.length > 0 && (
            <li className="flex flex-wrap items-baseline gap-x-3">
              <span>
                {t("periodsLine", {
                  count: new Set(report.periods.map((period) => period.period_id)).size,
                  amount: formatMoney(totals.period_expenses.technical_amount, currency),
                })}
              </span>
              <Link className={linkClass} href="/statistics?tab=costs&view=expenses">
                {t("openExpenses")}
              </Link>
            </li>
          )}
        </ul>
      </section>
    </div>
  );
}

/** Where the closed lots' cost went, largest first, with the loss it includes. */
function CostCategories({
  values,
  currency,
  loss,
}: {
  values: Record<string, string>;
  currency: string;
  loss: string | null;
}) {
  const [all, setAll] = useState(false);
  const entries = Object.entries(values).sort(([, a], [, b]) => Number(b) - Number(a));
  const [largest] = entries;
  if (largest === undefined) return null;
  const shown = all ? entries : entries.slice(0, CATEGORIES_SHOWN);
  return (
    <StatsPanel title={t("whereItWent")}>
      <div className="grid gap-3 p-4">
        <RankingList
          label={t("whereItWent")}
          links={false}
          scale={Number(largest[1])}
          items={shown.map(([key, amount]) => ({
            key,
            label: label(key),
            value: Number(amount),
            shown: formatMoney(amount, currency),
          }))}
        />
        {entries.length > CATEGORIES_SHOWN && (
          <Button
            size="sm"
            variant="ghost"
            className="justify-self-start"
            onClick={() => setAll(!all)}
          >
            {all ? t("showFewer") : t("showAllCategories", { count: entries.length })}
          </Button>
        )}
        {loss && <p className="border-t pt-3 text-sm text-muted-foreground">{loss}</p>}
      </div>
    </StatsPanel>
  );
}
