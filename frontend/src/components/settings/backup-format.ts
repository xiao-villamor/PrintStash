import type { BackupMeta } from "@/lib/api";
import { currentLocale, uiText } from "@/lib/locale";

export function backupFileCount(count: number | null | undefined): string {
  return count == null ? "—" : uiText("counts.files", { count });
}

/** Where an archive is, in the words the destinations use. */
export function backupPlace(backup: BackupMeta): string {
  return backup.location === "local" ? uiText("This machine") : backup.location;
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
