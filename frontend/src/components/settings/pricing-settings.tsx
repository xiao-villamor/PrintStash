import { PricingTemplatePicker } from "@/components/pricing-templates";
import { SettingsCard } from "@/components/settings-card";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { captureEditingBase } from "@/lib/api/editing";
import { parseDecimalInput } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { PricingRates } from "@/types/production-costing";

function parsePricingRate(value: string, maximum: number): number | null {
  const rate = parseDecimalInput(value);
  return rate !== null && rate <= maximum ? rate : null;
}

/** The margin and tax a new costing starts from. */
export function PricingSettings({ preferences }: { preferences: VaultPreferences }) {
  useUiLocale();
  const { config, pricingDraft, setPricingDraft } = preferences;
  const pricingRates = pricingDraft?.rates ?? {
    margin_percent: String(config?.pricing_defaults?.margin_percent ?? 0),
    tax_percent: String(config?.pricing_defaults?.tax_percent ?? 0),
  };
  const margin = parsePricingRate(pricingRates.margin_percent, 99.99);
  const tax = parsePricingRate(pricingRates.tax_percent, 100);
  const parsedPricing =
    margin === null || tax === null ? null : { margin_percent: margin, tax_percent: tax };
  const marginInvalid = pricingRates.margin_percent !== "" && margin === null;
  const taxInvalid = pricingRates.tax_percent !== "" && tax === null;
  const disabled = preferences.unavailable || preferences.blocked;

  function updatePricingDraft(rate: keyof PricingRates, value: string) {
    if (!config) return;
    setPricingDraft((previous) => ({
      rates: { ...(previous?.rates ?? pricingRates), [rate]: value },
      base: previous?.base ?? captureEditingBase(config),
    }));
  }

  async function savePricingDefaults() {
    if (!pricingDraft || !parsedPricing || disabled) return;
    await preferences.save({ kind: "pricing", value: parsedPricing }, pricingDraft.base, () =>
      uiText("Default pricing saved."),
    );
  }

  return (
    <SettingsCard
      title={uiText("Default pricing")}
      action={
        <Button asChild variant="outline" size="sm">
          <Link href="/profiles?tab=pricing">{uiText("Pricing templates")}</Link>
        </Button>
      }
    >
      <form
        aria-label={uiText("Default pricing")}
        className="space-y-4 p-4"
        onSubmit={(event) => {
          event.preventDefault();
          void savePricingDefaults();
        }}
      >
        <fieldset disabled={disabled} className="grid gap-4 @min-[32rem]:grid-cols-2">
          <FormField
            label={uiText("Default profit margin (%)")}
            hint={uiText("Profit as a share of the price before tax.")}
            error={marginInvalid ? uiText("Enter a margin from 0 to 99.99.") : undefined}
          >
            <Input
              inputMode="decimal"
              value={pricingRates.margin_percent}
              aria-invalid={marginInvalid || undefined}
              onChange={(event) => updatePricingDraft("margin_percent", event.target.value)}
              required
            />
          </FormField>
          <FormField
            label={uiText("Default sales tax (%)")}
            hint={uiText("Applied to the price before tax.")}
            error={taxInvalid ? uiText("Enter a tax rate from 0 to 100.") : undefined}
          >
            <Input
              inputMode="decimal"
              value={pricingRates.tax_percent}
              aria-invalid={taxInvalid || undefined}
              onChange={(event) => updatePricingDraft("tax_percent", event.target.value)}
              required
            />
          </FormField>
          <PricingTemplatePicker
            rates={parsedPricing}
            onApply={(rates) => {
              if (!config) return;
              setPricingDraft((previous) => ({
                rates: {
                  margin_percent: String(rates.margin_percent),
                  tax_percent: String(rates.tax_percent),
                },
                base: previous?.base ?? captureEditingBase(config),
              }));
            }}
          />
        </fieldset>
        <div className="flex justify-end gap-2">
          {pricingDraft && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={disabled}
              onClick={() => setPricingDraft(null)}
            >
              {uiText("Cancel")}
            </Button>
          )}
          <Button
            type="submit"
            size="sm"
            disabled={disabled || pricingDraft === null || parsedPricing === null}
            loading={preferences.saving("pricing")}
          >
            {uiText("Save default pricing")}
          </Button>
        </div>
      </form>
    </SettingsCard>
  );
}
