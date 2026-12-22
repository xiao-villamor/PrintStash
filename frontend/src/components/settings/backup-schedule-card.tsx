import { Check, Loader2 } from "lucide-react";
import type { BackupDestinations } from "@/components/settings/use-backup-destinations";
import { BackupDestinationRow } from "@/components/settings-backup-destination";
import { SettingsCard, SettingsEmptyRow, SettingsSwitch } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { inputClasses } from "@/components/ui/input";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

function BackupDestinationList({ destinations }: { destinations: BackupDestinations }) {
  const { t } = useI18n();
  const { policy: backupPolicy, connections, disabled } = destinations;
  const manualLocalBackupEnabled = backupPolicy.values?.manual_local_backup_enabled ?? true;
  const automaticLocalBackupEnabled = backupPolicy.values?.automatic_local_backup_enabled ?? true;
  return (
    <div className="@container/destinations">
      <div className="hidden grid-cols-[minmax(0,1fr)_5.5rem_5.5rem] gap-2 border-b py-2 text-xs text-muted-foreground @min-[21rem]/destinations:grid">
        <span>{t("settings.backupDestination")}</span>
        <span className="text-center">{t("settings.backupManualColumn")}</span>
        <span className="text-center">{t("settings.backupAutomaticColumn")}</span>
      </div>
      <div className="divide-y divide-border">
        <BackupDestinationRow
          name={t("settings.backupLocalDestination")}
          description={t("settings.backupLocalRequired")}
          disabled={disabled}
          manual={{
            checked: manualLocalBackupEnabled,
            onChange: (value) => backupPolicy.edit("manual_local_backup_enabled", value),
            ariaLabel: t("settings.backupLocalManual"),
          }}
          automatic={{
            checked: automaticLocalBackupEnabled,
            onChange: (value) => backupPolicy.edit("automatic_local_backup_enabled", value),
            ariaLabel: t("settings.backupLocalAutomatic"),
          }}
        />
        {connections.map((connection) => (
          <BackupDestinationRow
            key={connection.id}
            name={connection.name}
            description={
              connection.enabled
                ? connection.kind
                : `${connection.kind} · ${t("settings.backupDestinationPaused")}`
            }
            disabled={disabled}
            manual={{
              checked: connection.manual_backup_enabled,
              onChange: (value) =>
                destinations.select(connection.id, "manual_backup_enabled", value),
              ariaLabel: t("settings.backupUseManual", { name: connection.name }),
            }}
            automatic={{
              checked: connection.automatic_backup_enabled,
              onChange: (value) =>
                destinations.select(connection.id, "automatic_backup_enabled", value),
              ariaLabel: t("settings.backupUseAutomatic", {
                name: connection.name,
              }),
            }}
          />
        ))}
        {connections.length === 0 ? (
          <SettingsEmptyRow>{t("settings.backupNoRemoteDestinations")}</SettingsEmptyRow>
        ) : null}
      </div>
    </div>
  );
}

export function BackupScheduleCard({ destinations }: { destinations: BackupDestinations }) {
  const { t } = useI18n();
  const { policy: backupPolicy, disabled } = destinations;
  const automaticBackupsEnabled = backupPolicy.values?.automatic_backups_enabled ?? false;
  const automaticBackupTimeUtc = backupPolicy.values?.automatic_backup_time_utc ?? "02:00";
  return (
    <SettingsCard
      title={t("settings.backupPolicyTitle")}
      description={t("settings.backupPolicyDescription")}
      stackActionOnMobile
      footer={
        <button
          type="button"
          onClick={() => void destinations.save()}
          disabled={disabled || backupPolicy.blocked}
          className={BTN_SECONDARY}
        >
          {destinations.saving ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Check className="h-3.5 w-3.5" />
          )}
          {t("settings.backupPolicySave")}
        </button>
      }
    >
      <div className="space-y-3">
        <div>
          <div className="settings-preference-row">
            <span>
              {t("settings.backupAutomaticEnable")}
              <span className="settings-row-hint">
                {t("settings.backupAutomaticEnableDescription")}
              </span>
            </span>
            <SettingsSwitch
              checked={automaticBackupsEnabled}
              onChange={(value) => backupPolicy.edit("automatic_backups_enabled", value)}
              label={t("settings.backupAutomaticEnable")}
              disabled={disabled}
            />
          </div>
          <label className="settings-preference-row">
            <span>{t("settings.backupAutomaticTime")}</span>
            <input
              type="time"
              value={automaticBackupTimeUtc}
              onChange={(event) =>
                backupPolicy.edit("automatic_backup_time_utc", event.target.value)
              }
              disabled={destinations.timeDisabled || !automaticBackupsEnabled}
              className={cn(inputClasses, "w-full font-mono")}
            />
          </label>
        </div>

        <BackupDestinationList destinations={destinations} />
      </div>
    </SettingsCard>
  );
}
