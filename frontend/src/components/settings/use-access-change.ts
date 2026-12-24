import { useAccountGuard } from "@/components/settings/use-account-guard";
import { useAuth } from "@/lib/auth-context";
import { useAccessCommand, type AccessChange } from "@/lib/queries/settings-access";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";

/** Writes one person's access; each row owns its own, so rows never wait for each other. */
export function useAccessChange(userId: number) {
  const { user } = useAuth();
  const accountCurrent = useAccountGuard();
  const command = useAccessCommand();

  async function apply(change: AccessChange): Promise<boolean> {
    if (!user?.is_superuser || command.isPending) return false;
    const session = getSessionVersion();
    try {
      await command.mutateAsync({ actorId: user.id, session, userId, change });
      return accountCurrent(session);
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
      return false;
    }
  }

  return {
    apply,
    busy: command.isPending,
    /** What was just chosen, shown while the server confirms it. */
    pending: command.isPending ? command.variables.change : undefined,
  };
}
