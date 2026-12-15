import type { ReactNode } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import type { ExpenseLine } from "../expense-lines";
import { DecimalField } from "../expense-lines/decimal-field";
import { catalogText, expenseCategories } from "./text";

// SAFETY: Preserve the literal expense kinds for the checked select lookup.
const kinds = ["fixed", "unit", "duration", "percentage"] as const;

function lineOfKind(line: ExpenseLine, kind: ExpenseLine["kind"]): ExpenseLine {
  const common = { label: line.label, category: line.category };
  switch (kind) {
    case "fixed":
      return { ...common, kind, amount: "" };
    case "unit":
      return { ...common, kind, unit: "", unit_price: "", quantity: "1", indivisible: false };
    case "duration":
      return { ...common, kind, minutes: "", hourly_rate: "" };
    case "percentage":
      return { ...common, kind, rate: "", base_amount: "" };
  }
}

export function ExpenseFields({
  line,
  onChange,
  currencyField,
  budget = false,
  allowCommission = false,
}: {
  line: ExpenseLine;
  onChange: (line: ExpenseLine) => void;
  currencyField?: ReactNode;
  budget?: boolean;
  allowCommission?: boolean;
}) {
  return (
    <div className="grid gap-3">
      <div className={currencyField ? "grid grid-cols-[minmax(0,1fr)_7rem] gap-3" : undefined}>
        <label className="grid gap-1 text-sm">
          {catalogText("expenseLabel")}
          <Input
            required
            maxLength={200}
            value={line.label}
            onChange={(event) => onChange({ ...line, label: event.target.value })}
          />
        </label>
        {currencyField}
      </div>
      <div className={currencyField ? "grid grid-cols-2 gap-3" : "grid gap-3"}>
        <label className="grid gap-1 text-sm">
          {uiText("Category")}
          <select
            className={inputClasses}
            value={line.category}
            onChange={(event) => {
              const category = expenseCategories.find((item) => item === event.target.value);
              if (category) onChange({ ...line, category });
            }}
          >
            {expenseCategories
              .filter(
                (category) =>
                  category === line.category ||
                  !budget ||
                  (category !== "shipping" && (category !== "commission" || allowCommission)),
              )
              .map((category) => (
                <option key={category} value={category}>
                  {catalogText(category)}
                </option>
              ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          {catalogText("expenseType")}
          <select
            className={inputClasses}
            value={line.kind}
            onChange={(event) => {
              const kind = kinds.find((item) => item === event.target.value);
              if (kind) onChange(lineOfKind(line, kind));
            }}
          >
            {kinds
              .filter((kind) => !budget || kind !== "percentage" || kind === line.kind)
              .map((kind) => (
                <option key={kind} value={kind}>
                  {catalogText(kind)}
                </option>
              ))}
          </select>
        </label>
      </div>
      <TemplateValues line={line} onChange={onChange} />
    </div>
  );
}

function TemplateValues({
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
          label={catalogText("amount")}
          value={line.amount}
          onChange={(amount) => onChange({ ...line, amount })}
        />
      );
    case "unit":
      return (
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-sm">
            {catalogText("unitName")}
            <Input
              required
              maxLength={200}
              value={line.unit}
              onChange={(event) => onChange({ ...line, unit: event.target.value })}
            />
          </label>
          <DecimalField
            label={catalogText("unitPrice")}
            value={line.unit_price}
            onChange={(unit_price) => onChange({ ...line, unit_price })}
          />
          <DecimalField
            label={catalogText("quantity")}
            value={line.quantity}
            onChange={(quantity) => onChange({ ...line, quantity })}
          />
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              checked={line.indivisible}
              onChange={(indivisible) => onChange({ ...line, indivisible })}
            />
            {catalogText("indivisible")}
          </label>
        </div>
      );
    case "duration":
      return (
        <div className="grid grid-cols-2 gap-3">
          <DecimalField
            label={catalogText("minutes")}
            value={line.minutes}
            onChange={(minutes) => onChange({ ...line, minutes })}
          />
          <DecimalField
            label={catalogText("hourlyRate")}
            value={line.hourly_rate}
            onChange={(hourly_rate) => onChange({ ...line, hourly_rate })}
          />
        </div>
      );
    case "percentage":
      return (
        <div className="grid grid-cols-2 gap-3">
          <DecimalField
            label={catalogText("percentageRate")}
            value={line.rate}
            onChange={(rate) => onChange({ ...line, rate })}
          />
          <DecimalField
            label={catalogText("baseAmount")}
            value={line.base_amount}
            onChange={(base_amount) => onChange({ ...line, base_amount })}
          />
        </div>
      );
  }
}
