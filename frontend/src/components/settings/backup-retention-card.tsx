import { Check, Loader2 } from "lucide-react";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { inputClasses } from "@/components/ui/input";
import { captureEditingBase } from "@/lib/api/editing";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

export function BackupRetentionCard({ preferences }: { preferences: VaultPreferences }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { config, backupRetention: retention } = preferences;
  const saving = preferences.saving("backup-retention");

  async function saveBackupRetention() {
    if (retention.days === null || !config || preferences.locked) return;
    await preferences.save(
      { kind: "backup-retention", value: retention.days, draft: retention.text },
      retention.base ?? captureEditingBase(config),
      () => t("settings.backupRetentionSaved"),
    );
  }

  return (
    <SettingsCard
      title={t("settings.backupRetentionTitle")}
      description={t("settings.backupRetentionDescription")}
      stackActionOnMobile
      footer={
        <button
          type="button"
          onClick={saveBackupRetention}
          disabled={preferences.locked || retention.days === null}
          className={BTN_SECONDARY}
        >
          {saving ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Check className="h-3.5 w-3.5" />
          )}
          {t("settings.backupRetentionSave")}
        </button>
      }
    >
      <div>
        <div className="settings-preference-row">
          <span>
            <label htmlFor="backup-retention-days">{t("settings.backupRetentionLabel")}</label>
            <span id="backup-retention-hint" className="settings-row-hint">
              {uiText("Between 0 and 365 days.")}
            </span>
          </span>
          <input
            id="backup-retention-days"
            type="number"
            min={0}
            max={365}
            value={retention.text}
            disabled={!user?.is_superuser || saving || preferences.unavailable}
            onChange={(event) => retention.edit(event.target.value)}
            aria-invalid={retention.days === null}
            aria-describedby={
              retention.days === null
                ? "backup-retention-hint backup-retention-error"
                : "backup-retention-hint"
            }
            className={cn(inputClasses, "w-full font-mono")}
          />
        </div>
        {retention.days === null && (
          <p id="backup-retention-error" role="alert" className="mt-2 text-xs text-destructive">
            {t("settings.backupRetentionError")}
          </p>
        )}
      </div>
    </SettingsCard>
  );
}
