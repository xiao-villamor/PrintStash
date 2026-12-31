import { KeyRound, ShieldCheck } from "lucide-react";
import { BackupDestinationsCard } from "@/components/settings/backup-destinations-card";
import { BackupDialogs } from "@/components/settings/backup-dialogs";
import { BackupListCard } from "@/components/settings/backup-list-card";
import { BackupReviews } from "@/components/settings/backup-reviews";
import { BackupScheduleCard } from "@/components/settings/backup-schedule-card";
import { BackupStatusCard } from "@/components/settings/backup-status-card";
import { SettingsSaveBar } from "@/components/settings/settings-save-bar";
import { SnapshotDialogs } from "@/components/settings/snapshots/dialogs";
import { InterruptedRestoreBanner } from "@/components/settings/snapshots/prepared-snapshots";
import { SnapshotSettings } from "@/components/settings/snapshots/snapshot-settings";
import { useSnapshotText } from "@/components/settings/snapshots/text";
import { useSnapshots } from "@/components/settings/snapshots/use-snapshots";
import { UnownedBackups } from "@/components/settings/unowned-backups";
import { SettingsBanner } from "@/components/settings/settings-banner";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import {
  useBackupDestinations,
  type BackupDestinations,
} from "@/components/settings/use-backup-destinations";
import type { VaultPreferences } from "@/components/settings/use-vault-preferences";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import "./backup-settings.css";

function EncryptionKeyNotice() {
  const { t } = useI18n();
  return (
    <SettingsBanner
      icon={KeyRound}
      title={uiText("Keep your encryption key somewhere else")}
      detail={t("backup.keyNotice", { file: "db/.printstash-secrets-key" })}
    />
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
  archives,
  onAddStorage,
}: {
  active: boolean;
  preferences: VaultPreferences;
  archives: BackupArchives;
  onAddStorage: () => void;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const destinations = useBackupDestinations(active, preferences, archives.loading);
  const snapshotText = useSnapshotText();
  const snapshots = useSnapshots(active, snapshotText);

  async function refresh() {
    await Promise.all([
      archives.catalog.read.refetch(),
      ...archives.unowned.refetch(),
      preferences.read.refetch(),
      destinations.refetch(),
    ]);
  }

  return (
    <>
      <BackupDialogs archives={archives} />
      {snapshotText && user?.is_superuser && (
        <SnapshotDialogs
          active={active}
          snapshots={snapshots}
          text={snapshotText}
          dailyArchives={preferences.config?.automatic_backups_enabled ?? false}
          onAddStorage={onAddStorage}
        />
      )}
      {active && !user?.is_superuser && (
        <SettingsBanner icon={ShieldCheck} title={t("settings.backupAdministratorRequired")} />
      )}
      {active && user?.is_superuser && (
        <div className="settings-grouped">
          {snapshotText && <InterruptedRestoreBanner snapshots={snapshots} text={snapshotText} />}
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
          {snapshotText && <SnapshotSettings snapshots={snapshots} text={snapshotText} />}
          <EncryptionKeyNotice />
          <BackupSaveBar destinations={destinations} />
        </div>
      )}
    </>
  );
}
