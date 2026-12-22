import { useEffect, useRef } from "react";
import { useAuth } from "@/lib/auth-context";
import { getSessionVersion } from "@/lib/session-transport";

/**
 * Tells whether an answer still belongs to the account and the screen that asked
 * for it. A settings command can outlive both, and its result must not then be
 * reported to somebody else.
 */
export function useAccountGuard(): (session: number) => boolean {
  const { user } = useAuth();
  const live = useRef(true);
  const identity = useRef(user?.id ?? null);
  useEffect(() => {
    identity.current = user?.id ?? null;
  }, [user?.id]);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  return (session) =>
    live.current && session === getSessionVersion() && identity.current === user?.id;
}
