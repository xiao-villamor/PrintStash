import { Download, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { backupFileCount, shortOpaque } from "@/components/settings/backup-format";
import { formatBytes, formatDate } from "@/components/settings/settings-format";
import { UnownedBackups } from "@/components/settings/unowned-backups";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import type { BackupMeta } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { backupSourceKey } from "@/lib/queries/settings-backup-catalog";
import { storageOperationMessage } from "@/lib/storage-operations";

function BackupFacts({ backup }: { backup: BackupMeta }) {
  const { t } = useI18n();
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <p className="truncate text-sm font-medium text-foreground">
          {formatDate(backup.created_at)}
        </p>
        <span className="settings-status">{backup.location}</span>
        <span className="settings-status">
          {uiText("v{value1}", {
            value1: String(backup.app_version ?? ""),
          })}
        </span>
      </div>
      <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">{backup.backup_id}</p>
      <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
        {t("settings.backupSourceLocator", {
          source: backup.namespace
            ? `${backup.namespace} · ${backup.source_ref?.slice(0, 16) ?? "legacy source"}`
            : (backup.source_ref?.slice(0, 16) ?? "legacy source"),
        })}
      </p>
      <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
        {t("settings.backupProviderRef", {
          provider: shortOpaque(backup.provider_ref),
        })}
      </p>
      {backup.key && (
        <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
          {t("settings.backupExactKey", { key: backup.key })}
        </p>
      )}
      {backup.prefix && (
        <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
          {t("settings.backupPrefix", { prefix: backup.prefix })}
        </p>
      )}
      {backup.archive_sha256 && (
        <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
          {t("settings.backupSha256", {
            digest: shortOpaque(backup.archive_sha256),
          })}
        </p>
      )}
      {backup.candidate_kind && (
        <p className="mt-1 text-xs text-muted-foreground">
          {t("settings.backupCandidateKind", {
            kind: backup.candidate_kind,
          })}
        </p>
      )}
      <p className="mt-1 text-xs text-muted-foreground">
        {t("settings.backupSourceSummary", {
          files: backupFileCount(backup.file_count),
          size: formatBytes(backup.size_bytes),
          location: backup.location ?? "",
        })}
      </p>
      {backup.operations && !backup.operations.automatic_retention.allowed && (
        <p className="mt-2 text-xs text-muted-foreground">
          {storageOperationMessage(backup.operations.automatic_retention.reason, t)}
        </p>
      )}
      {backup.operations && !backup.operations.physical_delete.allowed && (
        <p className="mt-1 text-xs text-muted-foreground">
          {storageOperationMessage(backup.operations.physical_delete.reason, t)}
        </p>
      )}
      {backup.operations && (
        <p className="mt-1 text-xs text-muted-foreground">
          {storageOperationMessage(backup.operations.gc_witness.reason, t)}
        </p>
      )}
    </div>
  );
}

function BackupActions({ backup, archives }: { backup: BackupMeta; archives: BackupArchives }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-wrap gap-2 lg:justify-end">
      <button
        type="button"
        onClick={() => archives.download(backup)}
        disabled={
          archives.downloading !== null ||
          archives.restore.busy ||
          archives.creating ||
          !backup.source_ref
        }
        title={backup.source_ref ? undefined : t("settings.backupSourceUnavailable")}
        className={BTN_SECONDARY}
      >
        {archives.downloading === backupSourceKey(backup) ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Download className="h-3.5 w-3.5" />
        )}
        {uiText("Download")}
      </button>
      <button
        type="button"
        onClick={() => archives.restore.ask(backup)}
        disabled={
          archives.downloading !== null ||
          archives.restore.busy ||
          archives.creating ||
          !backup.source_ref
        }
        title={backup.source_ref ? undefined : t("settings.backupSourceUnavailable")}
        className={BTN_SECONDARY}
      >
        {uiText("Restore")}
      </button>
      <Button
        type="button"
        variant="danger"
        size="sm"
        onClick={() => archives.deletion.ask(backup)}
        disabled={
          archives.downloading !== null ||
          archives.restore.busy ||
          archives.creating ||
          archives.deletion.source !== null ||
          backup.operations?.physical_delete.allowed === false ||
          !backup.source_ref
        }
        title={backup.source_ref ? undefined : t("settings.backupSourceUnavailable")}
        aria-label={t("settings.backupDeleteAction")}
      >
        {archives.deletion.source === backupSourceKey(backup) ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Trash2 className="h-3.5 w-3.5" />
        )}
        {t("settings.backupDeleteAction")}
      </Button>
    </div>
  );
}

/** Every backup this Vault can recover from, and the archives it could adopt. */
export function BackupRestoreCard({
  archives,
  onRefresh,
}: {
  archives: BackupArchives;
  onRefresh: () => Promise<void>;
}) {
  const { user } = useAuth();
  useI18n();
  const { catalog, unowned, loading } = archives;
  return (
    <SettingsCard
      title={uiText("Restore backup")}
      description={uiText("Recover the vault database and stored files from a previous backup.")}
      action={
        <button
          type="button"
          onClick={() => void onRefresh()}
          disabled={!user?.is_superuser || loading}
          className={BTN_SECONDARY}
        >
          {loading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          ) : (
            <RefreshCw className="h-4 w-4" aria-hidden />
          )}
          {uiText("Refresh backups")}
        </button>
      }
    >
      <div className="divide-y divide-border">
        {catalog.read.isError && (
          <p role="alert" className="p-4 text-sm text-destructive">
            {uiText("Could not load backup sources.")}
          </p>
        )}
        {unowned.failed && (
          <p role="alert" className="p-4 text-sm text-destructive">
            {uiText("Some backup sources could not be loaded.")}
          </p>
        )}
        {!user?.is_superuser ? (
          <p className="p-4 sm:p-5 text-sm text-muted-foreground">
            {uiText("Superuser access is required.")}
          </p>
        ) : loading ? (
          <p className="p-4 sm:p-5 text-sm text-muted-foreground">{uiText("Loading...")}</p>
        ) : !catalog.read.isError &&
          !unowned.failed &&
          catalog.backups.length === 0 &&
          unowned.local.length === 0 &&
          unowned.s3.length === 0 &&
          unowned.remote.length === 0 ? (
          <p className="p-4 sm:p-5 text-sm text-muted-foreground">{uiText("No backups found.")}</p>
        ) : (
          <>
            <UnownedBackups archives={archives} />
            {catalog.backups.map((backup) => (
              <div
                key={backupSourceKey(backup)}
                className="grid gap-3 p-4 sm:p-5 lg:grid-cols-[1fr_auto] lg:items-center"
              >
                <BackupFacts backup={backup} />
                <BackupActions backup={backup} archives={archives} />
              </div>
            ))}
          </>
        )}
      </div>
    </SettingsCard>
  );
}
