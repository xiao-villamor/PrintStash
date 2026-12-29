import { useState } from "react";
import { LocaleToggle } from "@/components/locale-toggle";
import { CardMetricsEditor, ThemeTiles } from "@/components/settings-appearance-parts";
import {
  SettingsCard,
  SettingsGroupHead,
  SettingsScope,
  SettingsSwitch,
} from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import type { ViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { StartupSetting } from "@/features/workshop-home/startup-setting";
import { useAuth } from "@/lib/auth-context";
import {
  cardMetricsInDisplayOrder,
  DEFAULT_CARD_METRICS,
  readCardMetrics,
  writeCardMetrics,
  type CardMetricId,
} from "@/lib/card-metrics";
import { CURRENCY_OPTIONS } from "@/lib/currency";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  DEFAULT_METADATA_PREFERENCES,
  METADATA_FIELDS,
  readMetadataPreferences,
  writeMetadataPreferences,
  type MetadataPreferences,
} from "@/lib/metadata-preferences";
import {
  usePrinterCardImagePreference,
  writePrinterCardImagePreference,
} from "@/lib/printer-card-display";
import { useTelegramLanguage } from "@/lib/queries/settings-telegram";
import { setThemeMode, useThemeMode } from "@/lib/theme";
import { toast } from "@/lib/toast";

function useCardMetrics() {
  const [cardMetrics, setCardMetrics] = useState(readCardMetrics);

  function updateCardMetric(slot: 0 | 1 | 2, id: CardMetricId) {
    const next = cardMetricsInDisplayOrder(cardMetrics);
    next[slot] = id;
    setCardMetrics(next);
    writeCardMetrics(next);
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "printstash.card.metrics",
        newValue: JSON.stringify(next),
      }),
    );
  }

  function resetCardMetrics() {
    setCardMetrics(DEFAULT_CARD_METRICS);
    writeCardMetrics(DEFAULT_CARD_METRICS);
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "printstash.card.metrics",
        newValue: JSON.stringify(DEFAULT_CARD_METRICS),
      }),
    );
    toast.success(uiText("Card metrics reset."));
  }
  return { cardMetrics, updateCardMetric, resetCardMetrics };
}

function ModelCardMetrics({
  viewer,
  metrics: { cardMetrics, updateCardMetric, resetCardMetrics },
}: {
  viewer: ViewerPreferences;
  metrics: ReturnType<typeof useCardMetrics>;
}) {
  useUiLocale();
  return (
    <section
      className="settings-card scroll-mt-4"
      role="group"
      aria-label={uiText("Model card metrics")}
    >
      <SettingsGroupHead
        placement="outside"
        title={uiText("Model card metrics")}
        description={uiText(
          "Select a sample value to change the metric shown on your model cards.",
        )}
        action={
          <button type="button" onClick={resetCardMetrics} className={BTN_SECONDARY}>
            {uiText("Reset metrics")}
          </button>
        }
      />
      <CardMetricsEditor
        metrics={cardMetricsInDisplayOrder(cardMetrics)}
        onChange={updateCardMetric}
        showPreviewLabel={viewer.values.showCardPreviewLabel}
        onShowPreviewLabelChange={(showCardPreviewLabel) => viewer.save({ showCardPreviewLabel })}
      />
    </section>
  );
}

function useMetadataFields() {
  const [metadataPrefs, setMetadataPrefs] = useState(readMetadataPreferences);

  function updateMetadataPreference(field: keyof MetadataPreferences, visible: boolean) {
    const next = { ...metadataPrefs, [field]: visible };
    setMetadataPrefs(next);
    writeMetadataPreferences(next);
  }

  function resetMetadataPreferences() {
    setMetadataPrefs(DEFAULT_METADATA_PREFERENCES);
    writeMetadataPreferences(DEFAULT_METADATA_PREFERENCES);
    toast.success(uiText("Metadata display reset."));
  }

  function setAllMetadataPreferences(visible: boolean) {
    const next: MetadataPreferences = { ...metadataPrefs };
    for (const field of METADATA_FIELDS) next[field.id] = visible;
    setMetadataPrefs(next);
    writeMetadataPreferences(next);
  }
  return {
    metadataPrefs,
    updateMetadataPreference,
    resetMetadataPreferences,
    setAllMetadataPreferences,
  };
}

function ModelMetadataCard({
  fields: {
    metadataPrefs,
    updateMetadataPreference,
    resetMetadataPreferences,
    setAllMetadataPreferences,
  },
}: {
  fields: ReturnType<typeof useMetadataFields>;
}) {
  useUiLocale();
  return (
    <SettingsCard
      title={uiText("Model metadata")}
      description={uiText("Choose which metadata fields appear on model detail pages.")}
      action={
        <>
          <button
            type="button"
            onClick={() => setAllMetadataPreferences(true)}
            className={BTN_SECONDARY}
          >
            {uiText("Show all")}
          </button>
          <button
            type="button"
            onClick={() => setAllMetadataPreferences(false)}
            className={BTN_SECONDARY}
          >
            {uiText("Hide all")}
          </button>
          <button type="button" onClick={resetMetadataPreferences} className={BTN_SECONDARY}>
            {uiText("Reset")}
          </button>
        </>
      }
    >
      <div className="space-y-3 py-4">
        <p className="text-sm text-muted-foreground">
          {uiText("{value1} of {value2} shown", {
            value1: String(METADATA_FIELDS.filter((f) => metadataPrefs[f.id]).length),
            value2: String(METADATA_FIELDS.length),
          })}
        </p>
        <div className="grid gap-2 @min-[32rem]:grid-cols-2 @min-[48rem]:grid-cols-3">
          {METADATA_FIELDS.map((field) => (
            <label
              key={field.id}
              className="flex min-h-9 items-center gap-2 rounded-md border border-border bg-muted/30 px-3 py-1.5 text-sm text-foreground"
            >
              <Checkbox
                checked={metadataPrefs[field.id]}
                onChange={(visible) => updateMetadataPreference(field.id, visible)}
                ariaLabel={field.label}
              />
              {field.label}
            </label>
          ))}
        </div>
      </div>
    </SettingsCard>
  );
}

function PrintersAndPrintsCard({
  preferences,
  onAskForImages,
}: {
  preferences: VaultPreferences;
  onAskForImages: () => void;
}) {
  useUiLocale();
  const showPrinterCardImage = usePrinterCardImagePreference();
  const { config, intent } = preferences;
  const autoMarkKnownGood =
    intent?.kind === "auto-mark" ? intent.value : (config?.auto_mark_known_good ?? false);

  async function saveAutoMarkKnownGood(next: boolean) {
    if (!config || preferences.locked) return;
    await preferences.save({ kind: "auto-mark", value: next }, config, () =>
      next ? uiText("Auto-mark known good enabled.") : uiText("Auto-mark known good disabled."),
    );
  }

  return (
    <SettingsCard
      title={uiText("Printers and prints")}
      description={uiText(
        "Choose whether printer cards include a visual. Plain cards remain more compact and information-dense.",
      )}
    >
      <div className="settings-preference-fields">
        <div className="settings-preference-row">
          <div>
            <p className="text-sm font-medium text-foreground">
              {uiText("Show printer image on printer cards")}
            </p>
            <p className="mt-0.5 text-sm text-muted-foreground">
              {uiText("Shows a printer portrait in Fleet and printer details.")}
            </p>
          </div>
          <SettingsSwitch
            checked={showPrinterCardImage}
            onChange={(next) => {
              if (!next) updatePrinterCardImagePreference(false);
              else onAskForImages();
            }}
            label={uiText("Show printer image on printer cards")}
          />
        </div>
        <div className="settings-preference-row">
          <div>
            <p className="text-sm font-medium text-foreground">
              {uiText("Auto-mark known good on successful print")}
            </p>
            <p className="mt-0.5 text-sm text-muted-foreground">
              {uiText(
                "Automatically promote a revision to known-good after its first successful print sent from PrintStash. A manual failed/archived verdict is never overridden.",
              )}
            </p>
          </div>
          <SettingsSwitch
            checked={autoMarkKnownGood}
            disabled={preferences.locked}
            onChange={(next) => saveAutoMarkKnownGood(next)}
            label={uiText("Auto-mark known good on successful print")}
          />
        </div>
      </div>
    </SettingsCard>
  );
}

function CurrencyCard({ preferences }: { preferences: VaultPreferences }) {
  useUiLocale();
  const { config, intent } = preferences;
  const currency = intent?.kind === "currency" ? intent.value : (config?.currency ?? "");

  async function saveCurrency(next: string) {
    if (!config || preferences.locked) return;
    await preferences.save({ kind: "currency", value: next }, config, () =>
      uiText("Currency set to {value1}.", { value1: next }),
    );
  }

  return (
    <SettingsCard
      title={uiText("Currency")}
      description={uiText(
        "Currency used to display cost figures in statistics and filament pricing.",
      )}
    >
      <div className="settings-preference-fields">
        <div className="settings-preference-row">
          <label htmlFor="display-currency" className="text-field text-foreground">
            {uiText("Display currency")}
          </label>
          <select
            id="display-currency"
            value={currency}
            onChange={(event) => saveCurrency(event.target.value)}
            disabled={preferences.locked}
            className={INPUT}
          >
            {CURRENCY_OPTIONS.map((opt) => (
              <option key={opt.code} value={opt.code}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>
    </SettingsCard>
  );
}

function updatePrinterCardImagePreference(next: boolean) {
  writePrinterCardImagePreference(next);
  toast.success(
    next ? uiText("Printer card images enabled.") : uiText("Printer card images hidden."),
  );
}

/**
 * How PrintStash looks in this browser, and the display currency of the whole Vault.
 *
 * It stays mounted while another section is open: the choices read from this browser
 * when Settings opened, and the image warning, outlast the visit.
 *
 * Changing the card metrics announces the stored value with the event: a listener
 * that sees no value takes it for a deletion and would wipe the choice just written.
 */
export function AppearanceSettings({
  active,
  preferences,
  viewer,
}: {
  active: boolean;
  preferences: VaultPreferences;
  viewer: ViewerPreferences;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const themeMode = useThemeMode();
  const speakInTelegram = useTelegramLanguage();
  const metrics = useCardMetrics();
  const metadata = useMetadataFields();
  const [printerImageWarningOpen, setPrinterImageWarningOpen] = useState(false);
  return (
    <>
      <ConfirmModal
        open={printerImageWarningOpen}
        variant="default"
        onClose={() => setPrinterImageWarningOpen(false)}
        onConfirm={() => {
          updatePrinterCardImagePreference(true);
          setPrinterImageWarningOpen(false);
        }}
        title={uiText("Download third-party printer images?")}
        description={uiText(
          "Printer artwork will load from OrcaSlicer's GitHub repository. Images may be copyrighted or trademarked by their creators or printer manufacturers and remain subject to their original licenses. PrintStash does not own or redistribute them. Continue only if this use is permitted where you live.",
        )}
        confirmLabel={uiText("Download & enable")}
      />
      {active && (
        <div className="settings-grouped">
          {user?.is_superuser && preferences.read.isError && (
            <ErrorState
              message={t("settings.configLoadFailed")}
              retryLabel={t("Retry")}
              onRetry={() => void preferences.read.refetch()}
            />
          )}
          {user?.is_superuser && preferences.read.isPending && <p role="status">{t("Loading…")}</p>}

          <SettingsCard
            title={t("Theme and language")}
            description={t("Theme and language apply to this browser.")}
            action={<SettingsScope scope="browser" />}
          >
            <div className="pt-4">
              <div className="pb-4">
                <ThemeTiles value={themeMode} onChange={setThemeMode} />
              </div>
              <div className="settings-preference-row border-t border-border">
                <span>{t("locale.label")}</span>
                <LocaleToggle variant="field" onChoose={speakInTelegram} />
              </div>
            </div>
          </SettingsCard>

          <StartupSetting />
          <PrintersAndPrintsCard
            preferences={preferences}
            onAskForImages={() => setPrinterImageWarningOpen(true)}
          />
          <CurrencyCard preferences={preferences} />
          <ModelCardMetrics viewer={viewer} metrics={metrics} />
          <ModelMetadataCard fields={metadata} />
        </div>
      )}
    </>
  );
}
