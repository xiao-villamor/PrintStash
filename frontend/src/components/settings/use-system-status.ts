import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useAuth } from "@/lib/auth-context";
import { accessDenied } from "@/lib/queries/settings-access";
import {
  settingsHealthOptions,
  settingsReleaseOptions,
  settingsSystemKeys,
} from "@/lib/queries/settings-system";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";

export type SystemStatus = ReturnType<typeof useSystemStatus>;

/**
 * The server's health and release, read once for the whole screen: every section
 * reports a failed check, and moving between sections must not repeat it.
 */
export function useSystemStatus(shown: boolean) {
  const { user } = useAuth();
  const client = useQueryClient();
  const accountCurrent = useAccountGuard();
  const enabled = !!user?.is_superuser && shown;
  const healthRead = useQuery({ ...settingsHealthOptions(), enabled });
  const releaseRead = useQuery({ ...settingsReleaseOptions(), enabled });
  const health =
    user?.is_superuser && !(healthRead.isError && accessDenied(healthRead.error))
      ? (healthRead.data ?? null)
      : null;
  const releaseStatus =
    user?.is_superuser && !(releaseRead.isError && accessDenied(releaseRead.error))
      ? (releaseRead.data ?? null)
      : null;

  async function checkForUpdates(refresh = false) {
    if (!user?.is_superuser || releaseRead.isFetching) return;
    const session = getSessionVersion();
    await client.cancelQueries({ queryKey: settingsSystemKeys.release, exact: true });
    if (!accountCurrent(session)) return;
    try {
      await client.fetchQuery({ ...settingsReleaseOptions(refresh), staleTime: 0 });
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    }
  }

  return {
    health,
    storageHealth: health?.components?.storage ?? health?.storage ?? null,
    healthFailed: enabled && healthRead.isError,
    retryHealth: () => void healthRead.refetch(),
    releaseStatus,
    releaseFailed: enabled && releaseRead.isError,
    releaseChecking: releaseRead.isFetching,
    checkForUpdates,
  };
}
