import { InspectorSection, SoftCard } from "@/components/model-detail/inspector-section";
import { exactMoneyTitle, formatMoney } from "@/lib/currency";
import { uiText } from "@/lib/locale";
import type { BudgetAmounts, VersionedProductionEstimate } from "@/types/production-costing";
import { catalogText } from "./text";

export function BudgetBreakdown({
  estimate,
  amounts,
  preview,
}: {
  estimate: VersionedProductionEstimate;
  amounts: BudgetAmounts;
  preview: boolean;
}) {
  const { currency, pieces, budget } = estimate;
  const summary = [
    [catalogText("repeatable"), amounts.repeatable],
    [catalogText("failureProvision"), amounts.failure_provision],
    [catalogText("baseCost"), amounts.base_cost],
    [catalogText("perPiece"), amounts.cost_per_piece],
    [uiText("Price before tax"), amounts.price_before_tax],
    [catalogText("commission"), amounts.commission],
    [catalogText("margin"), amounts.margin],
    [catalogText("tax"), amounts.tax],
    [catalogText("finalPrice"), amounts.final_price],
  ];
  return (
    <InspectorSection
      title={uiText(preview ? "Production cost preview" : "Production cost breakdown")}
    >
      <SoftCard className="divide-y-0 p-3">
        <h3 className="mb-2 text-sm font-semibold">
          {catalogText("budgetTotals", { count: pieces })}
        </h3>
        <dl className="divide-y divide-border text-sm">
          {summary.map(([label, amount]) => (
            <div key={label} className="flex flex-wrap justify-between gap-x-3 py-1.5">
              <dt>{label}</dt>
              <dd className="font-medium tabular-nums" title={exactMoneyTitle(amount, currency)}>
                {formatMoney(amount, currency)}
              </dd>
            </div>
          ))}
        </dl>
        {budget.lines.length > 0 && (
          <dl className="mt-3 border-t border-border pt-2 text-sm">
            {budget.lines.map(({ line, scope }, index) => (
              <div key={index} className="flex flex-wrap justify-between gap-x-3 py-1.5">
                <dt className="wrap-anywhere">
                  {line.label} · {catalogText(scope)}
                </dt>
                <dd
                  className="tabular-nums"
                  title={exactMoneyTitle(amounts.line_amounts[index], currency)}
                >
                  {formatMoney(amounts.line_amounts[index], currency)}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </SoftCard>
    </InspectorSection>
  );
}
