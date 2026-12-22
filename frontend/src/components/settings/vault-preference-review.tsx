import { previewModeLabel } from "@/components/settings/preview-mode-label";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  previewMode,
  savedPreference,
  type PreferenceIntent,
} from "@/lib/queries/settings-preferences";

function preferenceLabel(intent: PreferenceIntent): string {
  switch (intent.kind) {
    case "multi-angle":
      return uiText("Multi-angle previews");
    case "recreate-embedded-covers":
      return uiText("Recreate embedded covers");
    case "auto-mark":
      return uiText("Auto-mark known good on successful print");
    case "currency":
      return uiText("Display currency");
    case "pricing":
      return uiText("Default pricing");
    case "thumbnail-width":
      return uiText("Model image quality");
    case "thumbnail-supersample":
      return uiText("Supersampling");
    case "backup-retention":
      return uiText("settings.backupRetentionTitle");
    case "trash-retention":
      return uiText("Trash retention");
  }
}

/** Settles a vault preference the server did not confirm, above whichever section is open. */
export function VaultPreferenceReview({ preferences }: { preferences: VaultPreferences }) {
  useUiLocale();
  const { user } = useAuth();
  const { state } = preferences;
  if (!user?.is_superuser || preferences.denied) return null;
  if (state.phase === "idle" || state.phase === "saving") return null;
  return (
    <div role="alert" className="mb-6 space-y-3 rounded-lg border border-border p-4 text-sm">
      <p>
        {uiText(state.problem === "conflict" ? "library.editConflict" : "library.saveUnconfirmed")}
      </p>
      <p>{preferenceLabel(state.intent)}</p>
      <Button
        size="sm"
        variant="outline"
        disabled={state.phase === "loading"}
        onClick={() => void preferences.review()}
      >
        {uiText("library.reviewLatest")}
      </Button>
      {state.phase === "ready" && (
        <section aria-label={uiText("library.latestVersion")} className="space-y-3">
          <h3 className="font-semibold">{uiText("library.latestVersion")}</h3>
          <p>
            {state.intent.kind === "multi-angle"
              ? previewModeLabel(previewMode(state.snapshot))
              : String(savedPreference(state.snapshot, state.intent))}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={preferences.read.isError}
              onClick={preferences.adopt}
            >
              {uiText("library.useLatest")}
            </Button>
            <Button
              size="sm"
              disabled={preferences.read.isError || !preferences.retryable}
              onClick={() => void preferences.retry()}
            >
              {uiText("library.retryDraft")}
            </Button>
          </div>
        </section>
      )}
    </div>
  );
}
