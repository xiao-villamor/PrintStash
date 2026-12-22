import type { BackupMeta } from "@/lib/api";
import type { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function backupFileCount(count: number | null | undefined): string {
  return count == null ? "—" : uiText("counts.files", { count });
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
