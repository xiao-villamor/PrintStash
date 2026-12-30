import { EmptyState } from "@/components/ui/empty-state";
import { ChartLine, ChevronRight, Files, Printer, RefreshCw, Layers } from "lucide-react";
import { type ReactNode } from "react";
import { Figure } from "@/components/statistics/figure";
import { RankingList } from "@/components/statistics/ranking-list";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { Button, buttonVariants } from "@/components/ui/button";
import { Chip } from "@/components/ui/chip";
import { Skeleton } from "@/components/ui/skeleton";
import type { CostReport } from "@/lib/api/cost-reports";
import { formatMoney } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { useSearchParams } from "@/lib/navigation";
import { cn } from "@/lib/utils";
import { Money } from "../cost-lots/presentation";
import { useReportLots } from "./access";
import { label, reportText as t } from "./text";

export type ReportDetail = "prints" | "trends" | "records";

const cell = "px-4 py-2.5 text-right font-mono tabular-nums";
const head = "px-4 py-2.5 text-right font-medium";

/** A decimal string over a count, for display only; the stored decimals stay exact. */
function perPiece(cost: string | null, accepted: string) {
  const pieces = Number(accepted);
  return cost === null || pieces <= 0 ? null : String(Number(cost) / pieces);
}

/** A reading that is missing, with the sentence that says why beside it. */
function Missing({ why }: { why: string }) {
  return (
    <span className="grid justify-items-end gap-0.5">
      <span className="text-muted-foreground">—</span>
      <span className="font-sans text-xs text-muted-foreground">{why}</span>
    </span>
  );
}

/** One of the three answers at the top of the closed lots. */
function Headline({ children }: { children: ReactNode }) {
  return <div className="min-w-0 p-4 wrap-anywhere">{children}</div>;
}

/**
 * Each destination shows the scope of the detail in the current report.
 */
function ReportDetails({
  report,
  onView,
}: {
  report: CostReport;
  onView: (view: ReportDetail) => void;
}) {
  const { n, eligible } = report.totals.attempts.cost_coverage;
  const pricing =
    eligible === 0
      ? null
      : n === 0
        ? t("printsNonePriced", { count: eligible })
        : n === eligible
          ? t("printsAllPriced", { count: eligible })
          : t("printsSomePriced", { n: formatNumber(n), count: eligible });
  const records =
    report.attempts.length +
    report.lots.length +
    report.shipments.length +
    report.adjustments.length +
    report.periods.length;
  const rows: { view: ReportDetail; title: string; note: string; icon: typeof Printer }[] = [
    {
      view: "prints",
      title: t("viewPrints"),
      note: pricing ?? t("noPrintsFinished"),
      icon: Printer,
    },
    {
      view: "trends",
      title: t("viewTrends"),
      note: t("trendsNote", { count: report.days.length }),
      icon: ChartLine,
    },
    {
      view: "records",
      title: t("viewRecords"),
      note: t("recordsNote", { count: records }),
      icon: Files,
    },
  ];
  return (
    <nav
      aria-label={t("reportDetails")}
      className="grid divide-y rounded-lg border bg-card @min-[44rem]/costs:grid-cols-3 @min-[44rem]/costs:divide-x @min-[44rem]/costs:divide-y-0"
    >
      {rows.map(({ view, title, note, icon: Icon }) => (
        <div key={view} className="min-w-0 p-1">
          <Button
            variant="ghost"
            type="button"
            data-report-view={view}
            aria-label={title}
            aria-description={note}
            className="h-full w-full justify-start gap-3 px-3 py-3 text-start whitespace-normal"
            onClick={() => onView(view)}
          >
            <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden />
            <span className="grid min-w-0 gap-0.5 wrap-anywhere">
              <span className="font-semibold">{title}</span>
              <span className="font-normal text-muted-foreground">{note}</span>
            </span>
            <ChevronRight className="ms-auto size-4 shrink-0 text-muted-foreground" aria-hidden />
          </Button>
        </div>
      ))}
    </nav>
  );
}

/** Where the closed lots' cost went: every category, largest first. */
function CostBreakdown({ values, currency }: { values: Record<string, string>; currency: string }) {
  const entries = Object.entries(values).sort(([, a], [, b]) => Number(b) - Number(a));
  const [largest] = entries;
  if (largest === undefined) return null;
  return (
    <StatsPanel title={t("costBreakdown")}>
      <div className="p-4">
        <RankingList
          label={t("costBreakdown")}
          links={false}
          scale={Number(largest[1])}
          items={entries.map(([key, amount]) => ({
            key,
            // A category the report has no name for still adds up; it reads as other costs.
            label: label(key) === key ? t("otherCosts") : label(key),
            value: Number(amount),
            shown: formatMoney(amount, currency),
          }))}
        />
      </div>
    </StatsPanel>
  );
}

/**
 * The report as a seller reads it: what the lots closed in the period cost,
 * what one accepted piece cost on average and how many are still available,
 * set right above the lots they come from, with the cost broken down beside
 * them and the detail one step away.
 */
export function ReportOverview({
  report,
  onView,
}: {
  report: CostReport;
  onView: (view: ReportDetail) => void;
}) {
  const { cut, totals, lots, days } = report;
  const { manufacturing } = totals;
  const currency = cut.currency;
  const params = useSearchParams();
  const reads = useReportLots(lots.map((lot) => lot.lot_id));
  // The lot opens with the report's period and view still in the URL, so the
  // Reports tab comes back to the same report.
  const lotHref = (id: number | null) => {
    const next = new URLSearchParams(params);
    next.set("view", "lots");
    if (id === null) next.delete("lot");
    else next.set("lot", String(id));
    return `/statistics?${next}`;
  };
  const live = new Map(
    reads.flatMap((read) => (read.data ? [[read.data.id, read.data] as const] : [])),
  );
  const pending = reads.some((read) => read.isPending);
  const failed = reads.filter((read) => read.isError);
  const stock = lots.map((lot) => live.get(lot.lot_id)?.available_units ?? null);
  // Availability counts only when every lot answered with a number.
  const available =
    !pending && stock.every((value) => value !== null)
      ? stock.reduce<number>((sum, value) => sum + (value ?? 0), 0)
      : null;
  const accepted = Number(manufacturing.accepted_units);
  const average = perPiece(manufacturing.technical_cost, manufacturing.accepted_units);
  const rows = [...lots].sort((a, b) => {
    const left = a.totals.technical_cost;
    const right = b.totals.technical_cost;
    if (left === null || right === null) return left === null ? (right === null ? 0 : 1) : -1;
    return Number(right) - Number(left);
  });
  const retry = failed.length > 0 && (
    <Button
      size="sm"
      variant="outline"
      type="button"
      className="justify-self-start"
      onClick={() => failed.forEach((read) => void read.refetch())}
    >
      <RefreshCw className="size-4" aria-hidden />
      {uiText("Retry")}
    </Button>
  );

  if (days.length === 0 || manufacturing.lot_count === 0)
    return (
      <div className="grid gap-4">
        <StatsPanel title={t("closedLots")}>
          <EmptyState
            icon={Layers}
            title={days.length === 0 ? t("empty") : t("noLotsClosed", { currency })}
            description={uiText("costLots.empty")}
            action={
              <Link
                className={buttonVariants({ variant: "outline", size: "sm" })}
                href={lotHref(null)}
              >
                {t("openLots")}
              </Link>
            }
          />
        </StatsPanel>
        {days.length > 0 && <ReportDetails report={report} onView={onView} />}
      </div>
    );

  const lossNote =
    manufacturing.loss_lot_count === 0
      ? null
      : manufacturing.loss_lot_cost === null
        ? t("lossCountOnly", { count: manufacturing.loss_lot_count })
        : t("lossIncludes", {
            count: manufacturing.loss_lot_count,
            amount: formatMoney(manufacturing.loss_lot_cost, currency),
          });

  // Without a breakdown the lots take its place.
  const breakdown = Object.keys(manufacturing.by_category).length > 0;
  return (
    <div className="grid gap-4">
      <div
        className={cn(
          "grid items-start gap-4",
          breakdown && "@min-[70rem]/costs:grid-cols-[minmax(0,2fr)_minmax(22rem,1fr)]",
        )}
      >
        <StatsPanel title={t("closedLots")}>
          <div className="grid divide-y divide-border @min-[44rem]/costs:grid-cols-3 @min-[44rem]/costs:divide-x @min-[44rem]/costs:divide-y-0">
            <Headline>
              <Figure
                size="md"
                label={t("productionCost")}
                shown={
                  manufacturing.technical_cost === null
                    ? null
                    : formatMoney(manufacturing.technical_cost, currency)
                }
                note={
                  <span className="text-sm">
                    {manufacturing.technical_cost === null
                      ? t("costMissing")
                      : t("closedCostNote", { count: manufacturing.lot_count })}
                  </span>
                }
              />
            </Headline>
            <Headline>
              <Figure
                size="md"
                label={t("averagePerPiece")}
                shown={average === null ? null : formatMoney(average, currency)}
                note={
                  <span className="text-sm">
                    {accepted === 0
                      ? t("allLoss")
                      : manufacturing.technical_cost === null
                        ? t("totalMissing")
                        : t("acceptedOf", {
                            accepted: formatNumber(accepted),
                            count: Number(manufacturing.produced_units),
                          })}
                  </span>
                }
              />
            </Headline>
            <Headline>
              {pending ? (
                <div className="grid gap-1.5">
                  <span className="text-sm text-muted-foreground">{t("availableNow")}</span>
                  <Skeleton className="h-8 w-28" />
                  <span className="text-sm text-muted-foreground">{t("checkingAvailability")}</span>
                </div>
              ) : (
                <Figure
                  size="md"
                  label={t("availableNow")}
                  shown={available === null ? null : t("piecesCount", { count: available })}
                  note={
                    <span className="grid gap-2 text-sm">
                      {available === null ? t("availabilityMissing") : t("fromTheseLots")}
                      {retry}
                    </span>
                  }
                />
              )}
            </Headline>
          </div>
          {lossNote && (
            <p className="border-t px-4 py-3 text-sm text-muted-foreground">{lossNote}</p>
          )}
          <div className="overflow-x-auto border-t">
            <table className="w-full table-fixed text-sm">
              <thead>
                <tr className="text-muted-foreground">
                  <th scope="col" className={cn(head, "w-2/5 text-left")}>
                    {t("colLot")}
                  </th>
                  <th scope="col" className={cn(head, "w-1/5")}>
                    {t("colLotCost")}
                  </th>
                  <th scope="col" className={cn(head, "w-1/5")}>
                    {t("colPerPiece")}
                  </th>
                  <th scope="col" className={cn(head, "w-1/5")}>
                    {t("colAvailable")}
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((lot) => {
                  const read = reads[lots.indexOf(lot)];
                  const now = live.get(lot.lot_id);
                  const loss = Number(lot.totals.accepted_units) === 0;
                  const cost = lot.totals.technical_cost;
                  return (
                    <tr key={lot.lot_id} className="border-t hover:bg-muted/50">
                      <th scope="row" className="px-4 py-2.5 text-left font-normal">
                        <span className="flex flex-wrap items-center gap-2">
                          {read?.isPending ? (
                            <Skeleton className="h-4 w-40" />
                          ) : (
                            <Link
                              href={lotHref(lot.lot_id)}
                              className="font-medium hover:underline"
                            >
                              {now?.reference ?? t("lotNameUnavailable")}
                            </Link>
                          )}
                          {loss && <Chip tone="destructive">{t("lossTag")}</Chip>}
                        </span>
                      </th>
                      <td className={cell}>
                        {cost === null ? (
                          <Missing why={t("lotCostMissing")} />
                        ) : (
                          <Money value={cost} currency={currency} />
                        )}
                      </td>
                      <td className={cell}>
                        {loss ? (
                          <span className="font-sans text-muted-foreground">
                            {t("noneAccepted")}
                          </span>
                        ) : cost === null ? (
                          <Missing why={t("lotCostMissing")} />
                        ) : (
                          <Money
                            value={perPiece(cost, lot.totals.accepted_units)}
                            currency={currency}
                          />
                        )}
                      </td>
                      <td className={cn(cell, "font-sans")}>
                        {read?.isPending ? (
                          <Skeleton className="ms-auto h-4 w-16" />
                        ) : now?.available_units == null ? (
                          <Missing why={t("lotAvailabilityMissing")} />
                        ) : (
                          t("piecesCount", { count: now.available_units })
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </StatsPanel>
        <CostBreakdown values={manufacturing.by_category} currency={currency} />
      </div>
      <ReportDetails report={report} onView={onView} />
    </div>
  );
}
