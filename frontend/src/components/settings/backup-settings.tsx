import { Loader2 } from "lucide-react";
import { BackupRunHistory } from "@/components/backup-run-history";
import { BackupDialogs } from "@/components/settings/backup-dialogs";
import { BackupRestoreCard } from "@/components/settings/backup-restore-card";
import { BackupRetentionCard } from "@/components/settings/backup-retention-card";
import { BackupReviews } from "@/components/settings/backup-reviews";
import { BackupScheduleCard } from "@/components/settings/backup-schedule-card";
import { useBackupArchives, type BackupArchives } from "@/components/settings/use-backup-archives";
import type { BackupCatalog } from "@/components/settings/use-backup-catalog";
import { useBackupDestinations } from "@/components/settings/use-backup-destinations";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { SettingsCard } from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_PRIMARY as BTN_PRIMARY,
} from "@/components/settings-controls";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

function ManualBackupCard({ archives }: { archives: BackupArchives }) {
  const { user } = useAuth();
  const { t } = useI18n();
  return (
    <SettingsCard
      title={uiText("Manual backup")}
      description={t("settings.backupManualDescription")}
      stackActionOnMobile
      action={
        <div className="flex flex-wrap gap-2">
          <label
            className={cn(
              BTN_SECONDARY,
              "cursor-action",
              (!user?.is_superuser || archives.uploading) && "pointer-events-none opacity-50",
            )}
          >
            {archives.uploading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {archives.uploading ? t("settings.backupUploading") : t("settings.backupUploadAction")}
            <input
              type="file"
              className="sr-only"
              aria-label={t("settings.backupUploadTitle")}
              accept=".tar.gz,application/gzip"
              disabled={!user?.is_superuser || archives.uploading}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) void archives.upload(file);
              }}
            />
          </label>
          <button
            type="button"
            onClick={archives.create}
            disabled={!user?.is_superuser || archives.creating}
            className={BTN_PRIMARY}
          >
            {archives.creating ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {uiText(" Backing up…")}
              </>
            ) : (
              uiText(" Backup now")
            )}
          </button>
        </div>
      }
    >
      <p className="settings-footnote pr-5">{t("settings.backupUploadDescription")}</p>
      <p className="settings-footnote pr-5">{t("settings.backupKeyNotice")}</p>
    </SettingsCard>
  );
}

/**
 * Making, scheduling and recovering backups.
 *
 * It stays mounted while another section is open: a backup, an upload or a restore
 * goes on and reports from there, and unsaved schedules and open confirmations stay.
 */
export function BackupSettings({
  active,
  preferences,
  catalog,
}: {
  active: boolean;
  preferences: VaultPreferences;
  catalog: BackupCatalog;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const archives = useBackupArchives(active, catalog);
  const destinations = useBackupDestinations(active, preferences, archives.loading);

  async function refresh() {
    if (!user?.is_superuser) return;
    await Promise.all([
      catalog.read.refetch(),
      ...archives.unowned.refetch(),
      preferences.read.refetch(),
      destinations.refetch(),
    ]);
  }

  return (
    <>
      <BackupDialogs archives={archives} />
      {active && (
        <div className="settings-grouped">
          {!user?.is_superuser && (
            <p className="text-sm text-muted-foreground">
              {t("settings.backupAdministratorRequired")}
            </p>
          )}
          <BackupReviews destinations={destinations} configRead={preferences.read} />
          {(preferences.read.isError || destinations.failed) && (
            <p role="alert" className="text-sm text-destructive">
              {uiText("Could not load backup settings.")}
            </p>
          )}
          <ManualBackupCard archives={archives} />
          <BackupScheduleCard destinations={destinations} />
          <BackupRetentionCard preferences={preferences} />
          {user?.is_superuser && (
            <BackupRunHistory onPublished={() => void catalog.read.refetch()} />
          )}
          <BackupRestoreCard archives={archives} onRefresh={refresh} />
        </div>
      )}
    </>
  );
}
