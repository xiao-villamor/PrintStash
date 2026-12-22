import { backupFileCount, shortOpaque } from "@/components/settings/backup-format";
import { formatBytes, formatDate } from "@/components/settings/settings-format";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

function LocalCandidates({ archives }: { archives: BackupArchives }) {
  const { t } = useI18n();
  const { unowned } = archives;
  if (unowned.local.length === 0) return null;
  return (
    <div className="space-y-3 border-b border-border p-4 sm:p-5">
      <div>
        <p className="text-sm font-semibold text-foreground">{t("settings.backupLegacyTitle")}</p>
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
          {t("settings.backupLegacyDescription")}
        </p>
      </div>
      {unowned.local.map((candidate) => (
        <div
          key={candidate.filename}
          className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
        >
          <div className="min-w-0">
            <p className="truncate font-mono text-xs text-foreground">{candidate.filename}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("settings.backupLegacySummary", {
                files: backupFileCount(candidate.file_count),
                size: formatBytes(candidate.size_bytes),
                version: candidate.app_version ?? "",
                date: formatDate(candidate.created_at),
              })}
            </p>
          </div>
          <button
            type="button"
            onClick={() => archives.adoption.local.ask(candidate)}
            disabled={archives.adoption.local.busy || archives.restore.busy || archives.creating}
            className={BTN_SECONDARY}
          >
            {t("settings.backupLegacyAdoptAction")}
          </button>
        </div>
      ))}
    </div>
  );
}

function S3Candidates({ archives }: { archives: BackupArchives }) {
  const { t } = useI18n();
  const { unowned } = archives;
  if (unowned.s3.length === 0) return null;
  return (
    <div className="space-y-3 border-b border-border p-4 sm:p-5">
      <div>
        <p className="text-sm font-semibold text-foreground">{t("settings.backupS3Title")}</p>
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
          {t("settings.backupS3Description")}
        </p>
      </div>
      {unowned.s3.map((candidate) => (
        <div
          key={candidate.source_ref ?? `${candidate.prefix}:${candidate.key}`}
          className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
        >
          <div className="min-w-0">
            <p className="truncate font-mono text-xs text-foreground">{candidate.key}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("settings.backupS3Namespace", {
                namespace: candidate.namespace ?? uiText("unavailable"),
              })}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("settings.backupProviderRef", {
                provider: shortOpaque(candidate.provider_ref),
              })}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("settings.backupS3Summary", {
                prefix: t("settings.backupPrefix", {
                  prefix: candidate.prefix,
                }),
                files: backupFileCount(candidate.file_count),
                size: formatBytes(candidate.size_bytes),
                version: candidate.app_version ?? "",
              })}
            </p>
            {candidate.candidate_kind && (
              <p className="mt-1 text-xs text-muted-foreground">
                {t("settings.backupCandidateKind", {
                  kind: candidate.candidate_kind,
                })}
              </p>
            )}
            <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
              {t("settings.backupSha256", {
                digest: `${candidate.archive_sha256?.slice(0, 16) ?? uiText("unavailable")}…`,
              })}
            </p>
          </div>
          <button
            type="button"
            onClick={() => archives.adoption.s3.ask(candidate)}
            disabled={
              archives.adoption.local.busy ||
              archives.adoption.s3.busy ||
              archives.restore.busy ||
              archives.creating ||
              !candidate.source_ref ||
              !candidate.archive_sha256
            }
            className={BTN_SECONDARY}
          >
            {t("settings.backupLegacyAdoptAction")}
          </button>
        </div>
      ))}
    </div>
  );
}

function RemoteCandidates({ archives }: { archives: BackupArchives }) {
  const { t } = useI18n();
  const { unowned } = archives;
  if (unowned.remote.length === 0) return null;
  return (
    <div className="space-y-3 border-b border-border p-4 sm:p-5">
      <div>
        <p className="text-sm font-semibold text-foreground">{t("settings.backupRemoteTitle")}</p>
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
          {t("settings.backupRemoteDescription")}
        </p>
      </div>
      {unowned.remote.map((candidate) => (
        <div
          key={`${candidate.connection_id}:${candidate.key}`}
          className="grid gap-3 rounded-lg border border-border p-3 lg:grid-cols-[1fr_auto] lg:items-center"
        >
          <div className="min-w-0">
            <p className="truncate font-mono text-xs text-foreground">{candidate.key}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {uiText("{value1} · {value2} · {value3} · v{value4}", {
                value1: String(candidate.connection_name ?? ""),
                value2: String(candidate.provider.toUpperCase() ?? ""),
                value3: String(formatBytes(candidate.size_bytes) ?? ""),
                value4: String(candidate.app_version ?? ""),
              })}
            </p>
            <p className="mt-1 truncate font-mono text-2xs text-muted-foreground">
              {t("settings.backupSha256", {
                digest: `${candidate.archive_sha256?.slice(0, 16) ?? uiText("unavailable")}…`,
              })}
            </p>
          </div>
          <button
            type="button"
            onClick={() => archives.adoption.remote.ask(candidate)}
            disabled={
              archives.adoption.remote.busy ||
              archives.restore.busy ||
              archives.creating ||
              archives.uploading ||
              !candidate.source_ref ||
              !candidate.archive_sha256
            }
            className={BTN_SECONDARY}
          >
            {t("settings.backupLegacyAdoptAction")}
          </button>
        </div>
      ))}
    </div>
  );
}

/** Archives that belong to no catalog yet, offered for adoption by where they were found. */
export function UnownedBackups({ archives }: { archives: BackupArchives }) {
  return (
    <>
      <LocalCandidates archives={archives} />
      <S3Candidates archives={archives} />
      <RemoteCandidates archives={archives} />
    </>
  );
}
