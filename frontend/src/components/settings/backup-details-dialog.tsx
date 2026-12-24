import { backupFileCount, backupPlace, shortOpaque } from "@/components/settings/backup-format";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import type { BackupMeta } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { storageOperationMessage } from "@/lib/storage-operations";

/** Exactly which archive a row stands for, and what may be done with it. */
export function BackupDetailsDialog({
  backup,
  onClose,
}: {
  backup: BackupMeta;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const facts: [string, string | null | undefined][] = [
    [uiText("Saved in"), backupPlace(backup)],
    [
      uiText("Contents"),
      `${backupFileCount(backup.file_count)}, ${formatBytes(backup.size_bytes)}`,
    ],
    [uiText("Backup ID"), backup.backup_id],
    [uiText("File"), backup.key],
    [uiText("Folder"), backup.prefix],
    [uiText("Namespace"), backup.namespace],
    [uiText("Source"), backup.source_ref?.slice(0, 16)],
    [uiText("Provider"), backup.provider_ref && shortOpaque(backup.provider_ref)],
    ["SHA-256", backup.archive_sha256 && shortOpaque(backup.archive_sha256)],
    [uiText("Found as"), backup.candidate_kind],
  ];
  const { operations } = backup;
  const notes = operations
    ? [
        ...(operations.automatic_retention.allowed ? [] : [operations.automatic_retention.reason]),
        ...(operations.physical_delete.allowed ? [] : [operations.physical_delete.reason]),
        operations.gc_witness.reason,
      ]
    : [];
  return (
    <Modal
      open
      onClose={onClose}
      title={formatDateTime(backup.created_at)}
      className="settings-dialog sm:max-w-130"
      footer={
        <Button variant="outline" onClick={onClose}>
          {uiText("Close")}
        </Button>
      }
    >
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        {facts.map(
          ([label, value]) =>
            value && (
              <div key={label} className="contents">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="wrap-anywhere">{value}</dd>
              </div>
            ),
        )}
      </dl>
      {notes.length > 0 && (
        <ul className="mt-4 grid gap-1.5 border-t border-border pt-4 text-field text-muted-foreground">
          {notes.map((reason) => (
            <li key={reason}>{storageOperationMessage(reason, t)}</li>
          ))}
        </ul>
      )}
    </Modal>
  );
}
