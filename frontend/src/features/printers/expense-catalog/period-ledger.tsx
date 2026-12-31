import { useState } from "react";
import { ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { ExpensePeriod } from "@/lib/api/expense-catalog";
import { formatMoney, sumAmounts } from "@/lib/currency";
import { currentLocale, uiText } from "@/lib/locale";
import { Money } from "../cost-lots/presentation";
import { catalogText, expenseDate, periodSpan } from "./text";

// A bill belongs to its expense date even when the covered period crosses months.
// Sort after combining pages, since the API cursor follows insertion order.
function groupReceipts(items: ExpensePeriod[]) {
  const receipts = [...items].sort(
    (a, b) => Date.parse(b.effective_at) - Date.parse(a.effective_at) || b.id - a.id,
  );
  const months = new Map<number, ExpensePeriod[]>();
  for (const receipt of receipts) {
    const date = new Date(receipt.effective_at);
    const month = new Date(date.getFullYear(), date.getMonth(), 1).getTime();
    const rows = months.get(month);
    if (rows) rows.push(receipt);
    else months.set(month, [receipt]);
  }
  return { receipts, months };
}

function Totals({ rows, asOf }: { rows: ExpensePeriod[]; asOf: number }) {
  const amounts = new Map<string, { counted: string[]; later: string[] }>();
  for (const { currency, effective_at, total } of rows) {
    const split = amounts.get(currency) ?? { counted: [], later: [] };
    (Date.parse(effective_at) > asOf ? split.later : split.counted).push(total);
    amounts.set(currency, split);
  }
  return (
    <span className="grid min-w-0 gap-1 text-end wrap-anywhere tabular-nums">
      {Array.from(amounts, ([currency, { counted, later }]) => (
        <span key={currency} className="grid">
          <span className="font-mono font-semibold">
            <Money currency={currency} value={sumAmounts([...counted, ...later])} />
          </span>
          {later.length > 0 && (
            <span className="grid text-sm font-normal text-muted-foreground">
              <span>
                {catalogText("effectiveSoFar", {
                  amount: formatMoney(sumAmounts(counted), currency),
                  date: expenseDate(new Date(asOf).toISOString()),
                })}
              </span>
              <span>
                {catalogText("scheduledAmount", {
                  amount: formatMoney(sumAmounts(later), currency),
                })}
              </span>
            </span>
          )}
        </span>
      ))}
    </span>
  );
}

const columns =
  "grid grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-x-4 gap-y-1 px-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,4fr)_minmax(0,4fr)_minmax(8rem,auto)_1rem]";

export function PeriodLedger({
  items,
  asOf,
  onOpen,
  partial,
  filtered,
}: {
  items: ExpensePeriod[];
  asOf: number;
  onOpen: (period: ExpensePeriod) => void;
  partial: boolean;
  filtered: boolean;
}) {
  const [month, setMonth] = useState<number | null>(null);
  const { receipts, months } = groupReceipts(items);
  const selected = month === null ? undefined : months.get(month);
  const monthLabel = new Intl.DateTimeFormat(currentLocale(), { month: "long", year: "numeric" });
  return (
    <div className="grid min-w-0 overflow-hidden rounded-lg border border-border lg:grid-cols-[21rem_minmax(0,1fr)]">
      {(partial || filtered) && (
        <p role="status" className="col-span-full border-b px-4 py-2 text-sm text-muted-foreground">
          {catalogText(partial ? "partialTotals" : "filteredTotals")}
        </p>
      )}
      <div className="min-w-0 border-b lg:border-e lg:border-b-0">
        <h3 className="bg-muted/40 px-4 py-2 text-sm font-medium">{catalogText("byMonth")}</h3>
        <div className="grid gap-1 border-t p-1">
          <Button
            type="button"
            variant="ghost"
            aria-pressed={!selected}
            onClick={() => setMonth(null)}
            className="h-auto flex-wrap justify-between gap-2 px-3 py-2 whitespace-normal aria-pressed:bg-accent aria-pressed:text-accent-foreground"
          >
            {catalogText("allMonths")}
            <Totals rows={receipts} asOf={asOf} />
          </Button>
          {Array.from(months, ([key, rows]) => (
            <Button
              key={key}
              type="button"
              variant="ghost"
              aria-pressed={month === key}
              className="h-auto flex-wrap justify-between gap-2 px-3 py-2 text-start font-normal whitespace-normal aria-pressed:bg-accent aria-pressed:text-accent-foreground"
              onClick={() => setMonth(key)}
            >
              {monthLabel.format(key)}
              <Totals rows={rows} asOf={asOf} />
            </Button>
          ))}
        </div>
      </div>
      <div className="min-w-0">
        <div
          className={columns + " hidden bg-muted/40 py-2 text-sm font-medium xl:grid"}
          aria-hidden
        >
          <span>{catalogText("reference")}</span>
          <span>{uiText("Period")}</span>
          <span>{uiText("costs.expenses")}</span>
          <span className="text-end">{uiText("Total")}</span>
        </div>
        {(selected ?? receipts).map((item) => (
          <div className="border-t p-1" key={item.id}>
            <Button
              type="button"
              variant="ghost"
              className={
                columns + " h-auto w-full px-3 py-2.5 text-start font-normal whitespace-normal"
              }
              onClick={() => onOpen(item)}
            >
              <span className="grid min-w-0 gap-1 wrap-anywhere">
                <span className="font-semibold">{item.reference}</span>
                <span className="text-muted-foreground">
                  {catalogText("recordedOn", { date: expenseDate(item.effective_at) })}
                </span>
              </span>
              <span className="order-last col-span-full xl:order-none xl:col-span-1">
                {periodSpan(item.starts_at, item.ends_at)}
              </span>
              <span className="order-last col-span-full wrap-anywhere xl:order-none xl:col-span-1">
                {item.lines.map(({ expense }) => expense.line.label).join(" · ")}
              </span>
              <span className="text-end font-mono text-base font-semibold tabular-nums">
                <Money value={item.total} currency={item.currency} />
              </span>
              <span className="sr-only">{catalogText("details")}</span>
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </Button>
          </div>
        ))}
      </div>
    </div>
  );
}
