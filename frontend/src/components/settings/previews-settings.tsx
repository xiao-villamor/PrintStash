import { useState } from "react";
import { Loader2 } from "lucide-react";
import { PreviewAppearanceSettings } from "@/components/preview-appearance-settings";
import {
  SettingsCard,
  SettingsScope,
  SettingsSegmented,
  SettingsSwitch,
} from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { previewModeLabel } from "@/components/settings/preview-mode-label";
import { selectedOption } from "@/components/settings/settings-format";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import type { ViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { ErrorState } from "@/components/ui/error-state";
import { useWorkMutation, workApi } from "@/features/work/queries";
import { useAuth } from "@/lib/auth-context";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { translateUiText, uiText } from "@/lib/locale";
import type { PreviewQuality } from "@/lib/preview-preferences";
import { previewMode, type PreferenceIntent } from "@/lib/queries/settings-preferences";
import { getSessionVersion, withSessionRequest } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { PreviewMode, ThumbnailSupersample } from "@/types/config";

const PREVIEW_QUALITIES = [
  "performance",
  "balanced",
  "detail",
] as const satisfies readonly PreviewQuality[];
const MODEL_THUMBNAIL_WIDTHS = [320, 640, 1280] as const;
const THUMBNAIL_SUPERSAMPLES = [
  "1x",
  "1.5x",
  "2x",
] as const satisfies readonly ThumbnailSupersample[];

function InteractivePreviewsCard({ viewer }: { viewer: ViewerPreferences }) {
  useUiLocale();
  return (
    <SettingsCard
      title={uiText("Interactive previews")}
      description={uiText(
        "Balance sharpness against GPU use in the 3D Model and G-code viewers. This preference is saved in this browser.",
      )}
      action={<SettingsScope scope="browser" />}
    >
      <div className="settings-preference-fields">
        <div className="settings-preference-row">
          <span>
            {uiText("Preview quality")}
            <span className="settings-row-hint">
              {uiText("Performance 1× · Balanced 1.5× · High detail 2×")}
            </span>
          </span>
          <SettingsSegmented
            label={uiText("Preview quality")}
            value={viewer.values.previewQuality}
            onChange={(value) =>
              viewer.save({
                previewQuality: selectedOption(PREVIEW_QUALITIES, value),
              })
            }
            options={[
              { value: "performance", label: uiText("Performance · 1×") },
              { value: "balanced", label: uiText("Balanced · 1.5×") },
              { value: "detail", label: uiText("High detail · 2×") },
            ]}
          />
        </div>
      </div>
    </SettingsCard>
  );
}

function PreviewModeChoice({
  selected: selectedPreviewMode,
  disabled,
  onChange,
}: {
  selected: PreviewMode;
  disabled: boolean;
  onChange: (mode: PreviewMode) => void;
}) {
  useUiLocale();
  return (
    <div className="settings-preference-row settings-preference-row--stack">
      <span>
        {uiText("Multi-angle previews")}
        <span className="settings-row-hint">
          {uiText(
            "Start with one thumbnail for faster imports. Enable four angle views, optionally adding top and bottom. Existing Models update in the background.",
          )}
        </span>
      </span>
      <div
        role="radiogroup"
        aria-label={uiText("Multi-angle previews")}
        className="grid w-full gap-2 @min-[36rem]:grid-cols-3"
      >
        {(["single", "oblique", "oblique-poles"] as const).map((mode) => {
          const selected = selectedPreviewMode === mode;
          return (
            <button
              key={mode}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={disabled}
              onClick={() => onChange(mode)}
              className={cn(
                "flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-left text-sm transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
                selected
                  ? "border-primary bg-primary/10"
                  : "border-border bg-muted/30 hover:bg-popover-hover",
              )}
            >
              <span
                aria-hidden
                className={cn(
                  "flex size-4 shrink-0 items-center justify-center rounded-full border",
                  selected ? "border-primary" : "border-border",
                )}
              >
                {selected && <span className="size-2 rounded-full bg-primary" />}
              </span>
              {previewModeLabel(mode)}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function useImageRecreation(mode: PreviewMode) {
  const workCommand = useWorkMutation(workApi, "always");
  const [previewBusy, setPreviewBusy] = useState<"rebuild" | null>(null);
  async function recreateModelImages() {
    const session = getSessionVersion();
    setPreviewBusy("rebuild");
    try {
      await withSessionRequest(async (request) => {
        await workCommand.mutateAsync({
          kind: "regenerate-in-order",
          derivatives: mode === "single" ? ["thumbnail"] : ["previews", "thumbnail"],
          signal: request.signal,
        });
        request.assertCurrent();
        toast.success(uiText("Model preview recreation queued. Follow it in Background work."));
      });
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    } finally {
      if (session === getSessionVersion()) setPreviewBusy(null);
    }
  }
  return { previewBusy, recreateModelImages };
}

function PreviewImagesCard({
  preferences,
  recreation: { previewBusy, recreateModelImages },
  mode: selectedPreviewMode,
}: {
  preferences: VaultPreferences;
  recreation: ReturnType<typeof useImageRecreation>;
  mode: PreviewMode;
}) {
  const { user } = useAuth();
  const { locale } = useI18n();
  const { config, intent } = preferences;
  const disabled = preferences.locked || previewBusy !== null;
  const modelThumbnailWidth =
    intent?.kind === "thumbnail-width" ? intent.value : (config?.model_thumbnail_width ?? 640);
  const thumbnailSupersample =
    intent?.kind === "thumbnail-supersample" ? intent.value : config?.model_thumbnail_supersample;
  const recreateEmbeddedCovers =
    intent?.kind === "recreate-embedded-covers"
      ? intent.value
      : (config?.prefer_rendered_3mf_preview ?? false);

  async function save(next: PreferenceIntent, saved: () => string) {
    if (!config || preferences.locked) return;
    await preferences.save(next, config, saved);
  }

  return (
    <SettingsCard
      title={uiText("Model preview images")}
      description={uiText(
        "Choose the resolution of generated Model card images. Higher settings take longer to render and use more memory and storage.",
      )}
      action={
        <>
          <SettingsScope scope="vault" />
          <button
            type="button"
            onClick={recreateModelImages}
            disabled={!user?.is_superuser || previewBusy !== null}
            className={BTN_SECONDARY}
          >
            {previewBusy === "rebuild" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {uiText("Recreate all images")}
          </button>
        </>
      }
    >
      <div className="settings-preference-fields">
        <div className="settings-preference-row">
          <span>
            {uiText("Model image quality")}
            <span className="settings-row-hint">
              {uiText("Compact 320 × 240 · Standard 640 × 480 · High 1280 × 960")}
            </span>
          </span>
          <SettingsSegmented
            label={uiText("Model image quality")}
            value={String(modelThumbnailWidth)}
            onChange={(value) =>
              void save(
                {
                  kind: "thumbnail-width",
                  value: selectedOption(MODEL_THUMBNAIL_WIDTHS, Number(value)),
                },
                () => uiText("Model image quality updated for new previews."),
              )
            }
            disabled={disabled}
            options={[
              ...(modelThumbnailWidth !== 320 &&
              modelThumbnailWidth !== 640 &&
              modelThumbnailWidth !== 1280
                ? [
                    {
                      value: String(modelThumbnailWidth),
                      label: `${translateUiText(locale, "Custom")} · ${modelThumbnailWidth} × ${Math.round((modelThumbnailWidth * 3) / 4)}`,
                    },
                  ]
                : []),
              { value: "320", label: uiText("Compact · 320 × 240") },
              { value: "640", label: uiText("Standard · 640 × 480") },
              { value: "1280", label: uiText("High · 1280 × 960") },
            ]}
          />
        </div>
        <div className="settings-preference-row">
          <span>
            {uiText("Supersampling")}
            <span className="settings-row-hint">
              {uiText(
                "Smoother edges take longer to render. Applies to Compact and Standard; High always renders at 1×.",
              )}
            </span>
          </span>
          <SettingsSegmented
            label={uiText("Supersampling")}
            value={thumbnailSupersample}
            onChange={(value) =>
              void save(
                {
                  kind: "thumbnail-supersample",
                  value: selectedOption(THUMBNAIL_SUPERSAMPLES, value),
                },
                () => uiText("Supersampling updated for new previews."),
              )
            }
            disabled={disabled}
            options={[
              { value: "1x", label: uiText("1×") },
              { value: "1.5x", label: uiText("1.5×") },
              { value: "2x", label: uiText("2×") },
            ]}
          />
        </div>
        <PreviewModeChoice
          selected={selectedPreviewMode}
          disabled={disabled}
          onChange={(value) =>
            void save({ kind: "multi-angle", value }, () =>
              uiText("Multi-angle preview setting saved."),
            )
          }
        />
        <div className="settings-preference-row">
          <span>
            {uiText("Recreate embedded covers")}
            <span className="settings-row-hint">
              {uiText(
                "Turn on to render new covers for 3MF files with a built-in picture. Turning off restores the built-in pictures. Covers update in the background.",
              )}
            </span>
          </span>
          <SettingsSwitch
            label={uiText("Recreate embedded covers")}
            checked={recreateEmbeddedCovers}
            onChange={(value) =>
              void save({ kind: "recreate-embedded-covers", value }, () =>
                uiText("Embedded cover setting saved."),
              )
            }
            disabled={disabled}
          />
        </div>
        <p className="settings-footnote">
          {uiText(
            "Quality changes apply to new images. Recreate all images to update existing Models in the background.",
          )}
        </p>
      </div>
    </SettingsCard>
  );
}

/**
 * The images generated for Models, and how sharp the interactive viewers are.
 *
 * Recreating every image keeps the current ones visible until each replacement is
 * ready, and asks for the views before the covers so one mesh load renders both.
 */
export function PreviewsSettings({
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
  const { config, intent } = preferences;
  const mode = intent?.kind === "multi-angle" ? intent.value : previewMode(config);
  const recreation = useImageRecreation(mode);
  if (!active) return null;
  return (
    <div className="settings-grouped">
      {user?.is_superuser && preferences.read.isError && (
        <ErrorState
          message={t("settings.configLoadFailed")}
          retryLabel={t("Retry")}
          onRetry={() => void preferences.read.refetch()}
        />
      )}
      {user?.is_superuser && preferences.read.isPending && <p role="status">{t("Loading…")}</p>}
      <InteractivePreviewsCard viewer={viewer} />
      <PreviewImagesCard preferences={preferences} recreation={recreation} mode={mode} />
      {user?.is_superuser && config?.preview_look && (
        <PreviewAppearanceSettings
          config={config}
          disabled={preferences.locked || recreation.previewBusy !== null}
        />
      )}
    </div>
  );
}
