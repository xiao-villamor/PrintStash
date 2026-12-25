import { useId, useState } from "react";

import { usePricingTemplatePage } from "@/components/pricing/use-pricing-template-page";
import { FormField } from "@/components/ui/form-field";
import { inputClasses } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import type { PricingRates } from "@/types/production-costing";

export function PricingTemplatePicker({
  rates,
  onApply,
}: {
  rates: PricingRates | null;
  onApply: (rates: PricingRates) => void;
}) {
  const id = useId();
  const [selected, select] = useState("");
  const { query, rows, navigation } = usePricingTemplatePage();

  if (query.isError) {
    return (
      <p role="alert" className="col-span-2 text-sm text-destructive">
        {uiText("Could not load pricing templates.")}
      </p>
    );
  }
  if (rows.length === 0 && !navigation) return null;
  const applied = rows.find(
    (row) =>
      row.id === selected &&
      row.margin_percent === rates?.margin_percent &&
      row.tax_percent === rates?.tax_percent,
  );

  return (
    <div className="col-span-2 space-y-2">
      <FormField label={uiText("Pricing template")} htmlFor={id}>
        <select
          id={id}
          className={inputClasses}
          value={applied?.id ?? ""}
          disabled={query.isPending || rows.length === 0}
          onChange={(event) => {
            const template = rows.find((row) => row.id === event.target.value);
            if (!template) return;
            select(template.id);
            onApply(template);
          }}
        >
          <option value="" disabled>
            {uiText("Select a template")}
          </option>
          {rows.map((row) => (
            <option key={row.id} value={row.id}>
              {row.name}
            </option>
          ))}
        </select>
      </FormField>
      {navigation}
    </div>
  );
}
