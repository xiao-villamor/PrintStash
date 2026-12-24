import { KeyRound } from "lucide-react";
import { BackupDestinationsCard } from "@/components/settings/backup-destinations-card";
import { BackupDialogs } from "@/components/settings/backup-dialogs";
import { BackupListCard } from "@/components/settings/backup-list-card";
import { BackupReviews } from "@/components/settings/backup-reviews";
import { BackupScheduleCard } from "@/components/settings/backup-schedule-card";
import { BackupStatusCard } from "@/components/settings/backup-status-card";
import { SettingsSaveBar } from "@/components/settings/settings-save-bar";
import { UnownedBackups } from "@/components/settings/unowned-backups";
import { useBackupArchives } from "@/components/settings/use-backup-archives";
import type { BackupCatalog } from "@/components/settings/use-backup-catalog";
import {
  useBackupDestinations,
  type BackupDestinations,
} from "@/components/settings/use-backup-destinations";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import "./backup-settings.css";

/** The backup leaves the key out on purpose, so losing the server loses it too. */
function EncryptionKeyNotice() {
  const { t } = useI18n();
  return (
    <div className="flex items-center gap-3 rounded-lg border border-border bg-card px-5 py-4">
      <KeyRound className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="min-w-0">
        <p className="text-sm font-medium">{uiText("Keep your encryption key somewhere else")}</p>
        <p className="text-field text-muted-foreground">
          {t("backup.keyNotice", { file: "db/.printstash-secrets-key" })}
        </p>
      </div>
    </div>
  );
}

function BackupSaveBar({ destinations }: { destinations: BackupDestinations }) {
  const { unsaved } = destinations;
  if (destinations.reviewing || !(unsaved.schedule || unsaved.destinations)) return null;
  return (
    <SettingsSaveBar
      saving={destinations.saving}
      disabled={destinations.saveDisabled}
      onDiscard={destinations.discard}
      onSave={() => void destinations.save()}
    >
      {unsaved.schedule && unsaved.destinations
        ? uiText("Unsaved changes in Daily backups and Where backups go")
        : unsaved.schedule
          ? uiText("Unsaved changes in Daily backups")
          : uiText("Unsaved changes in Where backups go")}
    </SettingsSaveBar>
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
  onAddStorage,
}: {
  active: boolean;
  preferences: VaultPreferences;
  catalog: BackupCatalog;
  onAddStorage: () => void;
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
          <BackupStatusCard archives={archives} />
          <BackupScheduleCard destinations={destinations} />
          <BackupDestinationsCard destinations={destinations} onAddStorage={onAddStorage} />
          <BackupListCard archives={archives} onRefresh={refresh} />
          <UnownedBackups archives={archives} />
          <EncryptionKeyNotice />
          <BackupSaveBar destinations={destinations} />
        </div>
      )}
    </>
  );
}
