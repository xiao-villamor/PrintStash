import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { formatNumber, parseDecimalInput } from "@/lib/format";
import { uiText } from "@/lib/locale";

export function FilamentSpoolPrice({
  currency,
  disabled,
  onApply,
}: {
  currency: string | null;
  disabled: boolean;
  onApply: (cost: string) => void;
}) {
  const priceId = useId();
  const weightId = useId();
  const [price, setPrice] = useState("");
  const [weight, setWeight] = useState("");
  const amount = parseDecimalInput(price);
  const grams = parseDecimalInput(weight);
  const cost = amount !== null && grams !== null && grams > 0 ? (amount / grams) * 1000 : null;
  const valid = cost !== null && Number.isFinite(cost);

  return (
    <fieldset className="col-span-full space-y-3 border-y py-3">
      <legend className="pr-2 text-sm font-medium">{uiText("Calculate from spool price")}</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField
          htmlFor={priceId}
          label={currency ? `${uiText("Spool price")} (${currency})` : uiText("Spool price")}
        >
          <Input
            id={priceId}
            inputMode="decimal"
            value={price}
            disabled={disabled}
            onChange={(event) => setPrice(event.target.value)}
          />
        </FormField>
        <FormField
          htmlFor={weightId}
          label={uiText("Net filament weight (g)")}
          hint={uiText("Exclude the empty spool.")}
        >
          <Input
            id={weightId}
            inputMode="decimal"
            value={weight}
            disabled={disabled}
            onChange={(event) => setWeight(event.target.value)}
          />
        </FormField>
        {!valid && !disabled && (
          <p id={priceId + "-reason"} className="text-xs text-muted-foreground sm:col-span-2">
            {uiText("Enter the spool price and net weight to calculate a cost per kg.")}
          </p>
        )}
        <Button
          aria-describedby={!valid && !disabled ? priceId + "-reason" : undefined}
          className="justify-self-start"
          size="sm"
          type="button"
          variant="outline"
          disabled={!valid || disabled}
          onClick={() => {
            if (valid)
              onApply(formatNumber(cost, { maximumFractionDigits: 4, useGrouping: false }));
          }}
        >
          {uiText("Use calculated cost per kg")}
        </Button>
      </div>
    </fieldset>
  );
}
