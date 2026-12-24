import type { BackupMeta } from "@/lib/api";
import type { useI18n } from "@/lib/i18n";
import { currentLocale, uiText } from "@/lib/locale";

export function backupFileCount(count: number | null | undefined): string {
  return count == null ? "—" : uiText("counts.files", { count });
}

/** Where an archive is, in the words the destinations use. */
export function backupPlace(backup: BackupMeta): string {
  return backup.location === "local" ? uiText("This machine") : backup.location;
}

export function backupSourceDescription(
  backup: BackupMeta,
  t: ReturnType<typeof useI18n>["t"],
): string {
  const source = backup.source_ref ?? "legacy source identity";
  const namespace = backup.namespace
    ? uiText(" · namespace {value1}", { value1: String(backup.namespace) })
    : "";
  const hash = backup.archive_sha256 ? ` · SHA-256 ${backup.archive_sha256.slice(0, 16)}…` : "";
  return t("settings.backupExactSource", {
    source: `${backup.location} · ${source}${namespace}${hash}`,
  });
}

export function restoreSourceDescription(
  backup: BackupMeta,
  t: ReturnType<typeof useI18n>["t"],
): string {
  return `${t("settings.backupRestoreWarning")} ${backupSourceDescription(backup, t)}`;
}

/** The start of an opaque reference, enough to compare two of them. */
export function shortOpaque(value: string | null | undefined): string {
  return value ? `${value.slice(0, 16)}…` : uiText("unavailable");
}

/** The newest backup, with every place that holds a copy of it. */
export function latestBackup(backups: readonly BackupMeta[]) {
  const newest = backups.reduce<BackupMeta | null>(
    (latest, backup) => (!latest || backup.created_at > latest.created_at ? backup : latest),
    null,
  );
  if (!newest) return null;
  const places = new Set(
    backups
      .filter((backup) => backup.backup_id === newest.backup_id)
      .map((backup) => backupPlace(backup)),
  );
  return { backup: newest, places: new Intl.ListFormat(currentLocale()).format(places) };
}
