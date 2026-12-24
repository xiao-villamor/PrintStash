import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { useRef } from "react";
import { backupFileCount, latestBackup } from "@/components/settings/backup-format";
import { formatBytes, formatDateTime } from "@/components/settings/settings-format";
import { SettingsBanner } from "@/components/settings/settings-banner";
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
  const safe = latest && !partial;
  return (
    <SettingsBanner
      label={uiText("Backup status")}
      live
      icon={known ? (safe ? CheckCircle2 : AlertTriangle) : undefined}
      tone={safe ? "success" : "warning"}
      title={
        catalog.read.isPending
          ? uiText("Checking your backups…")
          : catalog.read.isError
            ? uiText("Could not load backup sources.")
            : latest
              ? t("backup.last", { date: formatDateTime(latest.backup.created_at) })
              : uiText("No backups yet")
      }
      detail={
        !known
          ? undefined
          : !latest
            ? uiText("Make one now, then turn on daily backups below.")
            : partial
              ? t("settings.backupPartialNotice")
              : t("backup.lastDetail", {
                  size: formatBytes(latest.backup.size_bytes),
                  files: backupFileCount(latest.backup.file_count),
                  places: latest.places,
                })
      }
    >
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
    </SettingsBanner>
  );
}
