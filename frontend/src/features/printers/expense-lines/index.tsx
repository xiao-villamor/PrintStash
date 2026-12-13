import { ExpenseTemplatePicker } from "../expense-catalog/template-picker";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import type { ExpenseCategory, ExpenseLine, ExpenseScope } from "@/lib/api/attempt-receipts";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { DecimalField } from "./decimal-field";
import { expenseText } from "./text";

export type { ExpenseLine, ExpenseScope } from "@/lib/api/attempt-receipts";

const categories = {
  consumable: "Consumable",
  hardware: "Hardware",
  labor: "Labor",
  licensing: "Licensing",
  packaging: "Packaging",
  shipping: "Shipping",
  overhead: "Overhead",
  commission: "Commission",
  custom: "Custom",
} as const satisfies Record<ExpenseCategory, string>;

const kinds = {
  fixed: "Fixed amount",
  unit: "Per unit",
  duration: "By duration",
  percentage: "Percentage",
} as const satisfies Record<ExpenseLine["kind"], string>;

const headings = {
  attempt: "Attempt expenses",
  piece: "Per-piece expenses",
  lot: "Lot expenses",
  shipment: "Shipment expenses",
  period: "Period expenses",
} as const satisfies Record<ExpenseScope, string>;

const categoryOptions = Object.keys(categories).filter((value): value is ExpenseCategory =>
  Object.hasOwn(categories, value),
);
const kindOptions = Object.keys(kinds).filter((value): value is ExpenseLine["kind"] =>
  Object.hasOwn(kinds, value),
);

function newLine(
  kind: ExpenseLine["kind"],
  { category, label }: Pick<ExpenseLine, "category" | "label">,
): ExpenseLine {
  const common = { category, label };
  switch (kind) {
    case "fixed":
      return { ...common, kind, amount: "" };
    case "unit":
      return { ...common, kind, quantity: "1", unit: "", indivisible: false, unit_price: "" };
    case "duration":
      return { ...common, kind, minutes: "", hourly_rate: "" };
    case "percentage":
      return { ...common, kind, rate: "", base_amount: "" };
  }
}

const positiveDecimal = "(?=[0-9.]*[1-9])[0-9]{1,19}(?:[.][0-9]{1,6})?";
const wholeQuantity = "(?=[0-9]*[1-9])[0-9]{1,19}(?:[.]0{1,6})?";
const fractionalRate = "0{1,19}(?:[.][0-9]{1,6})?|0{0,18}1(?:[.]0{1,6})?";

function ExpenseInputs({
  line,
  onChange,
}: {
  line: ExpenseLine;
  onChange: (line: ExpenseLine) => void;
}) {
  switch (line.kind) {
    case "fixed":
      return (
        <DecimalField
          label={expenseText("Amount")}
          value={line.amount}
          onChange={(amount) => onChange({ ...line, amount })}
        />
      );
    case "unit":
      return (
        <>
          <DecimalField
            label={expenseText("Quantity")}
            value={line.quantity}
            pattern={line.indivisible ? wholeQuantity : positiveDecimal}
            onChange={(quantity) => onChange({ ...line, quantity })}
          />
          <label className="grid gap-1 text-sm">
            {expenseText("Unit")}
            <Input
              required
              maxLength={200}
              pattern=".*\S.*"
              value={line.unit}
              onChange={(event) => onChange({ ...line, unit: event.target.value })}
            />
          </label>
          <DecimalField
            label={expenseText("Unit price")}
            value={line.unit_price}
            onChange={(unit_price) => onChange({ ...line, unit_price })}
          />
          <label className="flex items-center gap-2 self-end pb-2 text-sm">
            <Checkbox
              checked={line.indivisible}
              onChange={(indivisible) => onChange({ ...line, indivisible })}
              ariaLabel={expenseText("Whole units only")}
            />
            {expenseText("Whole units only")}
          </label>
        </>
      );
    case "duration":
      return (
        <>
          <DecimalField
            label={expenseText("Minutes")}
            value={line.minutes}
            pattern={positiveDecimal}
            onChange={(minutes) => onChange({ ...line, minutes })}
          />
          <DecimalField
            label={expenseText("Hourly rate")}
            value={line.hourly_rate}
            onChange={(hourly_rate) => onChange({ ...line, hourly_rate })}
          />
        </>
      );
    case "percentage":
      return (
        <>
          <DecimalField
            label={expenseText("Rate (0–1)")}
            value={line.rate}
            pattern={fractionalRate}
            onChange={(rate) => onChange({ ...line, rate })}
          />
          <DecimalField
            label={expenseText("Base amount")}
            value={line.base_amount}
            onChange={(base_amount) => onChange({ ...line, base_amount })}
          />
        </>
      );
  }
}

export function ExpenseLines({
  value,
  onChange,
  currency,
  scope,
  allowTemplates = true,
}: {
  value: ExpenseLine[];
  onChange: (lines: ExpenseLine[]) => void;
  currency: string;
  scope: ExpenseScope;
  allowTemplates?: boolean;
}) {
  useUiLocale();
  const saleScope = scope === "lot" || scope === "shipment";
  // A row retains its input focus when siblings are deleted. Keys belong to
  // editor positions and never travel with the expense data over the wire.
  const [retainedPositions, setRetainedPositions] = useState<number[]>([]);
  const nextPosition = (retainedPositions.at(-1) ?? -1) + 1;
  const positions = value.map(
    (_, index) => retainedPositions[index] ?? nextPosition + index - retainedPositions.length,
  );
  function remove(index: number) {
    setRetainedPositions(positions.filter((_, candidate) => candidate !== index));
    onChange(value.filter((_, candidate) => candidate !== index));
  }

  return (
    <fieldset className="grid min-w-0 gap-3">
      <legend className="mb-2 text-sm font-medium">
        {expenseText(headings[scope])}
        {currency && <> · {currency}</>}
      </legend>
      {value.map((line, index) => {
        const position = positions[index];
        const change = (next: ExpenseLine) =>
          onChange(value.map((item, candidate) => (candidate === index ? next : item)));
        return (
          <fieldset key={position} className="min-w-0 rounded-md border border-border p-3">
            <legend className="px-1 text-sm text-muted-foreground">
              {expenseText("Expense {value1}", { value1: index + 1 })}
            </legend>
            <div className="grid grid-cols-2 gap-3">
              <label className="col-span-2 grid gap-1 text-sm">
                {expenseText("Label")}
                <Input
                  required
                  maxLength={200}
                  pattern=".*\S.*"
                  value={line.label}
                  onChange={(event) => change({ ...line, label: event.target.value })}
                />
              </label>
              <label className="grid gap-1 text-sm">
                {expenseText("Expense type")}
                <select
                  className={inputClasses}
                  value={line.kind}
                  onChange={(event) => {
                    const kind = kindOptions.find((option) => option === event.target.value);
                    if (kind) change(newLine(kind, line));
                  }}
                >
                  {kindOptions
                    .filter((kind) => saleScope || kind !== "percentage" || line.kind === kind)
                    .map((kind) => (
                      <option
                        key={kind}
                        value={kind}
                        disabled={!saleScope && kind === "percentage"}
                      >
                        {expenseText(kinds[kind])}
                      </option>
                    ))}
                </select>
              </label>
              <label className="grid gap-1 text-sm">
                {uiText("Category")}
                <select
                  className={inputClasses}
                  value={line.category}
                  onChange={(event) => {
                    const category = categoryOptions.find(
                      (option) => option === event.target.value,
                    );
                    if (category) change({ ...line, category });
                  }}
                >
                  {categoryOptions
                    .filter(
                      (category) =>
                        saleScope || category !== "commission" || line.category === category,
                    )
                    .map((category) => (
                      <option
                        key={category}
                        value={category}
                        disabled={!saleScope && category === "commission"}
                      >
                        {expenseText(categories[category])}
                      </option>
                    ))}
                </select>
              </label>
              <ExpenseInputs line={line} onChange={change} />
            </div>
            <Button
              className="mt-2"
              size="sm"
              type="button"
              variant="ghost"
              onClick={() => remove(index)}
              aria-label={expenseText("Remove expense {value1}", { value1: index + 1 })}
            >
              {uiText("Remove")}
            </Button>
          </fieldset>
        );
      })}
      <Button
        className="justify-self-start"
        size="sm"
        type="button"
        variant="outline"
        onClick={() => onChange([...value, newLine("fixed", { category: "custom", label: "" })])}
      >
        {expenseText("Add expense")}
      </Button>
      {allowTemplates && (
        <ExpenseTemplatePicker
          currency={currency}
          scope={scope}
          onSelect={(line) => onChange([...value, line])}
        />
      )}
    </fieldset>
  );
}
