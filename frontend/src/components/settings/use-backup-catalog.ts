import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth-context";
import { parseApiError } from "@/lib/errors";
import { backupSourcesOptions } from "@/lib/queries/settings-backup-catalog";

export type BackupCatalog = ReturnType<typeof useBackupCatalog>;

/** The backups this Vault owns: Overview reports the latest one, Backups manages them. */
export function useBackupCatalog(shown: boolean) {
  const { user } = useAuth();
  const read = useQuery({ ...backupSourcesOptions(), enabled: !!user?.is_superuser && shown });
  const denied = read.isError && [401, 403, 404].includes(parseApiError(read.error).status);
  return { read, denied, backups: user?.is_superuser && !denied ? (read.data ?? []) : [] };
}
