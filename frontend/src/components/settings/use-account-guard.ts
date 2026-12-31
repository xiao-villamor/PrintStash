import { useAuth } from "@/lib/auth-context";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import { useLatest } from "@/lib/use-latest";

/**
 * Tells whether an answer still belongs to the account and the screen that asked
 * for it. A settings command can outlive both, and its result must not then be
 * reported to somebody else.
 */
export function useAccountGuard(): (session: number) => boolean {
  const { user } = useAuth();
  const identity = useLatest(user?.id ?? null);
  const lifecycle = useCommandLifecycle();
  return (session) => lifecycle.isCurrent(session) && identity.current === user?.id;
}
