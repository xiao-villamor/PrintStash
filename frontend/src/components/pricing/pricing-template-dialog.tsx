import { useId, useState } from "react";
import { priceFor } from "@/components/model-detail/costing-defaults";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Switch } from "@/components/ui/switch";
import { usePricingTemplateCommands } from "@/features/library/model-detail";
import { formatMoney } from "@/lib/currency";
import { useFormValidation } from "@/lib/form-validation";
import { parseDecimalInput } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { PricingRates, PricingTemplate } from "@/types/production-costing";

function ExamplePrice({
  cost,
  rates,
  currency,
}: {
  cost: number;
  rates: PricingRates | null;
  currency: string | null;
}) {
  return (
    <p
      role="status"
      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-background px-4 py-3.5 text-field"
    >
      <span className="text-muted-foreground">
        {uiText("A print that costs you {cost}", { cost: formatMoney(cost, currency) })}
      </span>
      <span className="font-semibold">
        {uiText("sells for {price}", {
          price: formatMoney(rates && priceFor(cost, rates).final_price, currency),
        })}
      </span>
    </p>
  );
}

/** Names a margin and a tax, with the price they make of the example cost. */
export function PricingTemplateDialog({
  template,
  isDefault,
  defaultLocked,
  example,
  currency,
  onClose,
  onSaved,
}: {
  template: PricingTemplate | null;
  isDefault: boolean;
  defaultLocked: boolean;
  example: number | null;
  currency: string | null;
  onClose: () => void;
  onSaved: (rates: PricingRates, useAsDefault: boolean) => Promise<void>;
}) {
  useUiLocale();
  const id = useId();
  const validation = useFormValidation();
  const { createTemplate, updateTemplate } = usePricingTemplateCommands();
  const [name, setName] = useState(template?.name ?? "");
  const [margin, setMargin] = useState(String(template?.margin_percent ?? ""));
  const [tax, setTax] = useState(String(template?.tax_percent ?? "0"));
  const [useAsDefault, setUseAsDefault] = useState(isDefault);
  const busy = createTemplate.isPending || updateTemplate.isPending;
  const marginRate = parseDecimalInput(margin);
  const taxRate = parseDecimalInput(tax);
  const rates =
    marginRate !== null && marginRate <= 99.99 && taxRate !== null && taxRate <= 100
      ? { margin_percent: marginRate, tax_percent: taxRate }
      : null;

  async function save() {
    if (!name.trim() || !rates || busy) return;
    const next = { name: name.trim(), ...rates };
    const session = getSessionVersion();
    try {
      if (template) await updateTemplate.mutateAsync({ saved: template, template: next, session });
      else await createTemplate.mutateAsync({ template: next, session });
    } catch (error) {
      toast.error(error);
      return;
    }
    toast.success(uiText("Pricing template saved."));
    await onSaved(rates, useAsDefault);
  }

  return (
    <Modal
      open
      onClose={() => {
        if (!busy) onClose();
      }}
      title={template ? uiText("Edit pricing template") : uiText("New pricing template")}
      description={uiText("See the price while you choose the rates.")}
      className="settings-dialog sm:max-w-120"
      footer={
        <>
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={id} loading={busy}>
            {uiText("Save template")}
          </Button>
        </>
      }
    >
      <form
        {...validation.formProps}
        id={id}
        className="grid gap-4"
        onSubmit={(event) =>
          validation.handle(event, async () => {
            event.preventDefault();
            await save();
          })
        }
      >
        <FieldErrors errors={validation.errors}>
          <FormField label={uiText("Name")} htmlFor={`${id}-name`}>
            <Input
              id={`${id}-name`}
              required
              autoFocus
              maxLength={200}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </FormField>
          <div className="grid grid-cols-2 gap-4">
            <FormField
              label={uiText("Profit margin (%)")}
              htmlFor={`${id}-margin`}
              hint={uiText("Share of the price, not of the cost.")}
              hintId={`${id}-margin-hint`}
            >
              <Input
                id={`${id}-margin`}
                type="number"
                min={0}
                max={99.99}
                step="any"
                required
                aria-describedby={`${id}-margin-hint`}
                value={margin}
                onChange={(event) => setMargin(event.target.value)}
              />
            </FormField>
            <FormField label={uiText("Tax (%)")} htmlFor={`${id}-tax`}>
              <Input
                id={`${id}-tax`}
                type="number"
                min={0}
                max={100}
                step="any"
                required
                value={tax}
                onChange={(event) => setTax(event.target.value)}
              />
            </FormField>
          </div>
        </FieldErrors>
        {example !== null && <ExamplePrice cost={example} rates={rates} currency={currency} />}
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="text-sm">{uiText("Use for new estimates")}</p>
            {isDefault && (
              <p className="text-xs text-muted-foreground">
                {uiText("Make another template the default to change this.")}
              </p>
            )}
          </div>
          <Switch
            checked={useAsDefault}
            onChange={setUseAsDefault}
            label={uiText("Use for new estimates")}
            disabled={isDefault || defaultLocked}
            stateLabels={{ on: uiText("On"), off: uiText("Off") }}
          />
        </div>
      </form>
    </Modal>
  );
}
