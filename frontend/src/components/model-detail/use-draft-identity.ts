import { useLayoutEffect, useMemo, useRef } from "react";

/** Reopening the same selections starts a new draft for receipt handling. */
export function useDraftIdentity(draftKey: string | null) {
  const draftIdentity = useMemo(() => (draftKey === null ? null : Symbol()), [draftKey]);
  const latestDraft = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    latestDraft.current = draftIdentity;
    return () => {
      latestDraft.current = null;
    };
  }, [draftIdentity]);

  return { draftIdentity, latestDraft };
}
