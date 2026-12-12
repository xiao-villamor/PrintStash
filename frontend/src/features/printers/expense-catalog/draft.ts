import type { ExpenseCopy, ExpenseSelection, ExpenseUsage } from "@/lib/api/expense-catalog";
import type { ExpenseLine, ExpenseScope } from "../expense-lines";

export const budgetScopes = ["attempt", "piece", "lot"] as const;
export const periodScopes = ["period"] as const;

type SelectedRow = {
  key: string;
  selection: ExpenseSelection;
  line: ExpenseLine;
};

export type ExpenseDraft = {
  selected: SelectedRow[];
  manual: Partial<Record<ExpenseScope, ExpenseLine[]>>;
};

export function usageFor(line: ExpenseLine): ExpenseUsage | undefined {
  switch (line.kind) {
    case "fixed":
      return undefined;
    case "unit":
      return { kind: "unit", quantity: line.quantity };
    case "duration":
      return { kind: "duration", minutes: line.minutes };
    case "percentage":
      return { kind: "percentage", base_amount: line.base_amount };
  }
}

export function expenseDraft(copies: readonly ExpenseCopy[] = []): ExpenseDraft {
  return {
    selected: copies.map((copy, index) => {
      const { line, scope, note, external_reference } = copy;
      const selection: ExpenseSelection =
        copy.source === "catalog"
          ? {
              source: "catalog",
              scope,
              item_id: copy.item_id,
              version: copy.version,
              usage: usageFor(line),
              note,
              external_reference,
            }
          : { source: "manual", scope, line, note, external_reference };
      return { key: String(index), selection, line };
    }),
    manual: {},
  };
}

export function selectionsFor(
  draft: ExpenseDraft,
  scopes: readonly ExpenseScope[],
): ExpenseSelection[] {
  return [
    ...draft.selected.map(({ selection }) => selection),
    ...scopes.flatMap((scope) =>
      (draft.manual[scope] ?? []).map((line): ExpenseSelection => ({
        source: "manual",
        scope,
        line,
      })),
    ),
  ];
}

export function validExpenseLine(line: ExpenseLine) {
  const decimal = (value: string) => /^[0-9]{1,19}(\.[0-9]{1,6})?$/.test(value);
  if (!line.label.trim() || line.label.trim().length > 200) return false;
  switch (line.kind) {
    case "fixed":
      return decimal(line.amount);
    case "unit":
      return (
        !!line.unit.trim() &&
        line.unit.trim().length <= 200 &&
        decimal(line.unit_price) &&
        decimal(line.quantity) &&
        Number(line.quantity) > 0 &&
        (!line.indivisible || /^\d+(\.0+)?$/.test(line.quantity))
      );
    case "duration":
      return decimal(line.minutes) && Number(line.minutes) > 0 && decimal(line.hourly_rate);
    case "percentage":
      return decimal(line.rate) && Number(line.rate) <= 1 && decimal(line.base_amount);
  }
}

export function validExpenseDraft(draft: ExpenseDraft) {
  return (
    draft.selected.every(({ line }) => validExpenseLine(line)) &&
    Object.values(draft.manual).every((lines) => lines.every(validExpenseLine))
  );
}
