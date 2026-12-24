import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { useRef } from "react";
import { backupFileCount, latestBackup } from "@/components/settings/backup-format";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import type { BackupArchives } from "@/components/settings/use-backup-archives";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Whether the library is protected right now, and the two ways to add a backup. */
export function BackupStatusCard({ archives }: { archives: BackupArchives }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const picker = useRef<HTMLInputElement>(null);
  const { catalog, creating, uploading } = archives;
  const latest = latestBackup(catalog.backups);
  const partial = latest?.backup.outcome === "partial";
  const known = !catalog.read.isPending && !catalog.read.isError;
  const Icon = latest && !partial ? CheckCircle2 : AlertTriangle;
  return (
    <section
      aria-label={uiText("Backup status")}
      className="flex flex-wrap items-center gap-x-3 gap-y-3 rounded-lg border border-border bg-card px-5 py-4"
    >
      {known && (
        <Icon
          aria-hidden
          className={
            latest && !partial ? "size-4 shrink-0 text-success" : "size-4 shrink-0 text-warning"
          }
        />
      )}
      <div className="min-w-0 flex-1 basis-60" role="status">
        <p className="text-sm font-medium">
          {catalog.read.isPending
            ? uiText("Checking your backups…")
            : catalog.read.isError
              ? uiText("Could not load backup sources.")
              : latest
                ? t("backup.last", { date: formatDateTime(latest.backup.created_at) })
                : uiText("No backups yet")}
        </p>
        {known && (
          <p className="text-field text-muted-foreground">
            {latest
              ? partial
                ? t("settings.backupPartialNotice")
                : t("backup.lastDetail", {
                    size: formatBytes(latest.backup.size_bytes),
                    files: backupFileCount(latest.backup.file_count),
                    places: latest.places,
                  })
              : uiText("Make one now, then turn on daily backups below.")}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        <input
          ref={picker}
          type="file"
          className="sr-only"
          tabIndex={-1}
          aria-label={t("settings.backupUploadTitle")}
          accept=".tar.gz,application/gzip"
          disabled={!user?.is_superuser || uploading}
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) void archives.upload(file);
          }}
        />
        <Button
          variant="outline"
          size="sm"
          loading={uploading}
          disabled={!user?.is_superuser}
          onClick={() => picker.current?.click()}
        >
          {uploading ? t("settings.backupUploading") : uiText("Upload backup")}
        </Button>
        <Button
          size="sm"
          loading={creating}
          disabled={!user?.is_superuser}
          onClick={() => void archives.create()}
        >
          {creating ? uiText("Backing up…") : uiText("Back up now")}
        </Button>
      </div>
    </section>
  );
}
