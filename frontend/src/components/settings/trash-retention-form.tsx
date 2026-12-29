import { Save, Trash2 } from "lucide-react";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_PRIMARY as BTN_PRIMARY,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import { captureEditingBase } from "@/lib/api/editing";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

/**
 * How long deleted items are kept, as one line above the list: with a long list, a
 * policy card below it is out of sight exactly when it matters.
 */
export function TrashRetentionForm({ preferences }: { preferences: VaultPreferences }) {
  useUiLocale();
  const { user } = useAuth();
  const { config, trashRetention: retention } = preferences;
  const saving = preferences.saving("trash-retention");
  const saveDisabled = preferences.locked || retention.days === null;

  async function saveTrashRetention() {
    if (retention.days === null || !config || preferences.locked) return;
    await preferences.save(
      { kind: "trash-retention", value: retention.days, draft: retention.text },
      retention.base ?? captureEditingBase(config),
      () => uiText("Trash retention updated."),
    );
  }

  return (
    <form
      aria-label={uiText("Trash retention")}
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-card px-4 py-3.5 text-sm sm:px-5"
      onSubmit={(event) => {
        event.preventDefault();
        if (!saveDisabled) void saveTrashRetention();
      }}
    >
      <span className="grid size-8 shrink-0 place-items-center rounded-md bg-foreground/10 text-muted-foreground">
        <Trash2 className="size-4" aria-hidden />
      </span>
      <label htmlFor="trash-retention-days" className="font-medium text-foreground">
        {uiText("Keep deleted items for")}
      </label>
      <input
        id="trash-retention-days"
        type="number"
        min={-1}
        inputMode="numeric"
        aria-describedby={
          retention.days === null
            ? "trash-retention-hint trash-retention-error"
            : "trash-retention-hint"
        }
        aria-invalid={retention.days === null}
        value={retention.text}
        onChange={(event) => retention.edit(event.target.value)}
        disabled={!user?.is_superuser || preferences.unavailable || saving}
        className={cn(INPUT, "w-20 rounded-md font-mono")}
      />
      <span className="text-foreground">{uiText("days")}</span>
      <span id="trash-retention-hint" className="text-xs text-muted-foreground">
        {uiText(
          "Items become eligible for cleanup after this many days. Use -1 to keep them indefinitely.",
        )}
      </span>
      {retention.days === null && (
        <span id="trash-retention-error" role="alert" className="w-full text-xs text-destructive">
          {uiText("Enter a whole number of days, or -1 to keep items indefinitely.")}
        </span>
      )}
      <span className="ml-auto flex gap-2">
        {retention.edited && (
          <button
            type="button"
            className={BTN_SECONDARY}
            disabled={saving}
            onClick={retention.discard}
          >
            {uiText("Cancel")}
          </button>
        )}
        <button type="submit" disabled={saveDisabled || !retention.edited} className={BTN_PRIMARY}>
          {saving ? (
            uiText("Saving")
          ) : (
            <>
              <Save className="size-3.5" aria-hidden="true" />
              {uiText("Save retention")}
            </>
          )}
        </button>
      </span>
    </form>
  );
}
