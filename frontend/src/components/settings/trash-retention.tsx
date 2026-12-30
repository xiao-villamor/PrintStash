import { useId } from "react";
import { Trash2 } from "lucide-react";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/** The server keeps deleted items for good when the window is negative. */
const FOREVER = -1;
const WINDOWS = [7, 30, 90, FOREVER];

/**
 * How long deleted items are kept, as one line above the list: with a long list, a
 * policy card below it is out of sight exactly when it matters. The choice saves
 * itself: it only decides what "Review expired" offers, and deletes nothing.
 */
export function TrashRetention({ preferences }: { preferences: VaultPreferences }) {
  const { t } = useI18n();
  const id = useId();
  const { config, intent } = preferences;
  const shown = intent?.kind === "trash-retention" ? intent.value : config?.trash_retention_days;
  const windows =
    shown === undefined || WINDOWS.includes(shown)
      ? WINDOWS
      : [...WINDOWS, shown].sort((a, b) => (a < 0 ? 1 : b < 0 ? -1 : a - b));
  const label = (days: number) =>
    days < 0 ? t("telemetryRetention.forever") : t("telemetryRetention.days", { count: days });

  async function save(value: number) {
    if (!config || preferences.locked) return;
    await preferences.save({ kind: "trash-retention", value }, config, () =>
      t("Trash retention updated."),
    );
  }

  return (
    <section
      aria-label={t("Trash retention")}
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-card px-4 py-3.5 text-sm sm:px-5"
    >
      <span className="grid size-8 shrink-0 place-items-center rounded-md bg-foreground/10 text-muted-foreground">
        <Trash2 className="size-4" aria-hidden />
      </span>
      <label htmlFor={id} className="font-medium text-foreground">
        {t("Keep deleted items for")}
      </label>
      <select
        id={id}
        className={cn(SETTINGS_FIELD, "w-auto")}
        value={shown ?? ""}
        disabled={preferences.locked}
        onChange={(event) => void save(Number(event.target.value))}
      >
        {shown === undefined && <option value="">—</option>}
        {windows.map((days) => (
          <option key={days} value={days}>
            {label(days)}
          </option>
        ))}
      </select>
    </section>
  );
}
