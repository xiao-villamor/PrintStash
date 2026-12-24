import { Plus } from "lucide-react";
import { useId, useState } from "react";
import "@/components/settings-panel.css";
import "./pricing-panel.css";
import { priceFor } from "@/components/model-detail/costing-defaults";
import { PricingTemplateDialog } from "@/components/pricing/pricing-template-dialog";
import { usePricingTemplatePage } from "@/components/pricing/use-pricing-template-page";
import { SettingsCard, SettingsEmptyRow, SettingsRowMenu } from "@/components/settings-card";
import { useVaultPreferences } from "@/components/settings/use-vault-preferences";
import { VaultPreferenceReview } from "@/components/settings/vault-preference-review";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { usePricingTemplateCommands } from "@/features/library/model-detail";
import { captureEditingBase } from "@/lib/api/editing";
import { formatMoney } from "@/lib/currency";
import { userMessage } from "@/lib/errors";
import { formatPercent, parseDecimalInput } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { PricingRates, PricingTemplate } from "@/types/production-costing";

const EXAMPLE_COST = "6.00";

function sameRates(a: PricingRates, b: PricingRates | undefined): boolean {
  return a.margin_percent === b?.margin_percent && a.tax_percent === b.tax_percent;
}

function RateCells({ rates, example }: { rates: PricingRates; example: number | null }) {
  const price = example === null ? null : priceFor(example, rates);
  return (
    <>
      <span role="cell" className="pricing-figure">
        {formatPercent(rates.margin_percent)}
      </span>
      <span role="cell" className="pricing-figure">
        {formatPercent(rates.tax_percent)}
      </span>
      <span role="cell" className="pricing-figure text-muted-foreground">
        {formatMoney(price?.price_before_tax, null)}
      </span>
      <span role="cell" className="pricing-figure">
        {formatMoney(price?.final_price, null)}
      </span>
    </>
  );
}

function DefaultBadge() {
  return (
    <span className="rounded-full bg-foreground/10 px-2 py-0.5 text-xs font-medium text-foreground/80">
      {uiText("Default")}
    </span>
  );
}

/**
 * How a cost becomes a price: named margin and tax rates, one of them the default.
 *
 * The default is not a flag on a template. It is the pair of rates new estimates start
 * from, so a template is the default while it holds those rates.
 */
export function PricingPanel({ admin }: { admin: boolean }) {
  useUiLocale();
  const exampleId = useId();
  const { query, rows, navigation, returnToFirstPage } = usePricingTemplatePage();
  const { deleteTemplate } = usePricingTemplateCommands();
  const preferences = useVaultPreferences(admin);
  const [exampleText, setExampleText] = useState(EXAMPLE_COST);
  const [editing, setEditing] = useState<PricingTemplate | "new" | null>(null);
  const [deleting, setDeleting] = useState<PricingTemplate | null>(null);

  const { config } = preferences;
  const defaults = config?.pricing_defaults;
  const currency = config?.currency ?? null;
  const example = parseDecimalInput(exampleText);
  const locked = preferences.unavailable || preferences.blocked;
  const unnamedDefault =
    defaults && query.isSuccess && !rows.some((row) => sameRates(row, defaults)) ? defaults : null;

  async function makeDefault(rates: PricingRates) {
    if (!config || locked || sameRates(rates, defaults)) return;
    const { margin_percent, tax_percent } = rates;
    await preferences.save(
      { kind: "pricing", value: { margin_percent, tax_percent } },
      captureEditingBase(config),
      () => uiText("New estimates now start from these rates."),
    );
  }

  async function remove(template: PricingTemplate) {
    try {
      await deleteTemplate.mutateAsync({ id: template.id, session: getSessionVersion() });
      setDeleting(null);
      if (rows.length === 1) returnToFirstPage();
      toast.success(uiText("Pricing template deleted."));
    } catch (error) {
      toast.error(error);
    }
  }

  return (
    <div className="max-w-[84.25rem]">
      <VaultPreferenceReview preferences={preferences} />
      <SettingsCard
        title={uiText("Pricing")}
        description={uiText(
          "The default is used in every new Model estimate. Margin is your profit as a share of the price before tax.",
        )}
        action={
          <>
            <label htmlFor={exampleId} className="text-field text-muted-foreground">
              {uiText("Example cost")}
            </label>
            <Input
              id={exampleId}
              inputMode="decimal"
              value={exampleText}
              aria-invalid={example === null || undefined}
              onChange={(event) => setExampleText(event.target.value)}
              className="h-8 w-24 font-mono"
            />
            {currency && <span className="text-field text-muted-foreground">{currency}</span>}
            {admin && (
              <Button size="sm" onClick={() => setEditing("new")}>
                <Plus className="size-4" aria-hidden />
                {uiText("New template")}
              </Button>
            )}
          </>
        }
      >
        {query.isPending ? (
          <p role="status" className="py-4 text-sm text-muted-foreground">
            {uiText("Loading…")}
          </p>
        ) : query.isError ? (
          <ErrorState
            layout="inline"
            className="my-4"
            title={uiText("Could not load pricing templates.")}
            message={userMessage(query.error)}
            onRetry={() => void query.refetch()}
            retrying={query.isFetching}
          />
        ) : rows.length === 0 && !unnamedDefault ? (
          <SettingsEmptyRow>{uiText("No pricing templates yet.")}</SettingsEmptyRow>
        ) : (
          <div
            role="table"
            aria-label={uiText("Pricing templates")}
            className="settings-table"
            data-table="pricing"
          >
            <div role="row" className="settings-table-head">
              <span role="columnheader">{uiText("Name")}</span>
              <span role="columnheader">{uiText("Margin")}</span>
              <span role="columnheader">{uiText("Tax")}</span>
              <span role="columnheader">{uiText("Price before tax")}</span>
              <span role="columnheader">{uiText("Customer pays")}</span>
              <span role="columnheader">
                <span className="sr-only">{uiText("Actions")}</span>
              </span>
            </div>
            {unnamedDefault && (
              <div role="row" className="settings-table-row">
                <span role="cell">
                  <span className="flex flex-wrap items-center gap-2 font-medium">
                    {unnamedDefault.margin_percent === 0 && unnamedDefault.tax_percent === 0
                      ? uiText("At cost, no tax")
                      : uiText("Rates without a name")}
                    <DefaultBadge />
                  </span>
                  {admin && (
                    <span className="text-field text-muted-foreground">
                      {uiText("Used until you make a template the default.")}
                    </span>
                  )}
                </span>
                <RateCells rates={unnamedDefault} example={example} />
                <span role="cell" />
              </div>
            )}
            {rows.map((template) => {
              const isDefault = sameRates(template, defaults);
              return (
                <div
                  key={template.id}
                  role="row"
                  aria-label={template.name}
                  className="settings-table-row"
                >
                  <span
                    role="cell"
                    className="flex flex-wrap items-center gap-2 font-medium wrap-anywhere"
                  >
                    {template.name}
                    {isDefault && <DefaultBadge />}
                  </span>
                  <RateCells rates={template} example={example} />
                  <span role="cell" className="flex items-center justify-end gap-1">
                    {admin && !isDefault && (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={locked}
                        aria-label={uiText("Make {name} the default", { name: template.name })}
                        onClick={() => void makeDefault(template)}
                      >
                        {uiText("Make default")}
                      </Button>
                    )}
                    {admin && (
                      <SettingsRowMenu
                        label={uiText("More actions for {value1}", { value1: template.name })}
                        items={[
                          { label: uiText("Edit"), onSelect: () => setEditing(template) },
                          {
                            label: uiText("Delete"),
                            danger: true,
                            onSelect: () => setDeleting(template),
                          },
                        ]}
                      />
                    )}
                  </span>
                </div>
              );
            })}
          </div>
        )}
      </SettingsCard>
      {navigation && <div className="mt-3">{navigation}</div>}
      {editing && (
        <PricingTemplateDialog
          template={editing === "new" ? null : editing}
          isDefault={editing !== "new" && sameRates(editing, defaults)}
          defaultLocked={locked}
          example={example}
          currency={currency}
          onClose={() => setEditing(null)}
          onSaved={async (rates, useAsDefault) => {
            if (editing === "new") returnToFirstPage();
            setEditing(null);
            if (useAsDefault) await makeDefault(rates);
          }}
        />
      )}
      {deleting && (
        <ConfirmModal
          open
          onClose={() => setDeleting(null)}
          busy={deleteTemplate.isPending}
          title={uiText("Delete pricing template?")}
          description={
            sameRates(deleting, defaults)
              ? uiText("New estimates keep using these rates until you choose another default.")
              : deleting.name
          }
          confirmLabel={uiText("Delete template")}
          onConfirm={() => void remove(deleting)}
        />
      )}
    </div>
  );
}
