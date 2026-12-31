import { backupFileCount, backupPlace } from "@/components/settings/backup-format";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import { useLostCredentialsText } from "@/components/settings/lost-credentials/text";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

function AdoptionDialogs({ adoption }: { adoption: BackupArchives["adoption"] }) {
  const { t } = useI18n();
  const { local, s3, remote } = adoption;
  return (
    <>
      <ConfirmModal
        open={local.target !== null}
        variant="default"
        onClose={() => {
          if (!local.busy) local.ask(null);
        }}
        onConfirm={local.confirm}
        busy={local.busy}
        title={t("settings.backupLegacyConfirmTitle")}
        description={
          local.target
            ? t("settings.backupLegacyConfirmDescription", {
                filename: local.target.filename,
                files: backupFileCount(local.target.file_count),
                size: formatBytes(local.target.size_bytes),
              })
            : ""
        }
        confirmLabel={t("settings.backupLegacyAdoptAction")}
      />
      <ConfirmModal
        open={s3.target !== null}
        variant="default"
        onClose={() => {
          if (!s3.busy) s3.ask(null);
        }}
        onConfirm={s3.confirm}
        busy={s3.busy}
        title={t("settings.backupS3ConfirmTitle")}
        description={
          s3.target
            ? t("settings.backupS3ConfirmDescription", {
                key: s3.target.key,
                namespace: s3.target.namespace ?? uiText("unavailable"),
                hash: s3.target.archive_sha256?.slice(0, 16) ?? uiText("unavailable"),
              })
            : ""
        }
        confirmLabel={t("settings.backupLegacyAdoptAction")}
      />
      <ConfirmModal
        open={remote.target !== null}
        variant="default"
        onClose={() => {
          if (!remote.busy) remote.ask(null);
        }}
        onConfirm={remote.confirm}
        busy={remote.busy}
        title={t("settings.backupRemoteConfirmTitle")}
        description={
          remote.target
            ? t("settings.backupRemoteConfirmDescription", {
                key: remote.target.key,
                connection: remote.target.connection_name,
                hash: remote.target.archive_sha256?.slice(0, 16) ?? uiText("unavailable"),
              })
            : ""
        }
        confirmLabel={t("settings.backupLegacyAdoptAction")}
      />
    </>
  );
}

function LostCredentialsDialog({ restore }: { restore: BackupArchives["restore"] }) {
  const text = useLostCredentialsText();
  const filesUnreachable = restore.lost.some(({ kind }) => kind === "storage");
  if (text === null) return null;
  return (
    <Modal
      open={restore.lost.length > 0}
      onClose={restore.acknowledge}
      title={text("title")}
      description={text(filesUnreachable ? "storageDescription" : "description")}
      className="settings-dialog sm:max-w-md"
      footer={<Button onClick={restore.acknowledge}>{text("continue")}</Button>}
    >
      <ul className="grid gap-2 text-sm">
        {restore.lost.map(({ kind, name }, index) => {
          const label = text(`kind.${kind}`);
          return (
            <li key={index} className="wrap-anywhere">
              {name === null ? label : text("named", { kind: label, name })}
            </li>
          );
        })}
      </ul>
    </Modal>
  );
}

/** The confirmations of the Backups section; an open one stays while the section changes. */
export function BackupDialogs({ archives }: { archives: BackupArchives }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { catalog, restore, deletion } = archives;
  return (
    <>
      <ConfirmModal
        open={restore.target !== null && !catalog.denied && !!user?.is_superuser}
        onClose={() => restore.ask(null)}
        onConfirm={restore.confirm}
        busy={restore.busy}
        title={uiText("Restore backup?")}
        description={
          restore.target
            ? t("settings.backupRestoreConfirmDescription", {
                date: formatDateTime(restore.target.created_at),
                place: backupPlace(restore.target),
                files: backupFileCount(restore.target.file_count),
                size: formatBytes(restore.target.size_bytes),
              })
            : ""
        }
        confirmLabel={uiText("Restore")}
      />
      <ConfirmModal
        open={deletion.target !== null && !catalog.denied && !!user?.is_superuser}
        onClose={() => {
          if (deletion.source === null) deletion.ask(null);
        }}
        onConfirm={deletion.confirm}
        busy={deletion.source !== null}
        title={t("settings.backupDeleteConfirmTitle")}
        description={
          deletion.target
            ? t("settings.backupDeleteConfirmDescription", {
                date: formatDateTime(deletion.target.created_at),
                place: backupPlace(deletion.target),
              })
            : ""
        }
        confirmLabel={t("settings.backupDeleteAction")}
      />
      <LostCredentialsDialog restore={restore} />
      <AdoptionDialogs adoption={archives.adoption} />
    </>
  );
}
