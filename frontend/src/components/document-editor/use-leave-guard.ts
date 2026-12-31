import { useBlocker } from "@tanstack/react-router";
import { useEffect, useRef } from "react";

import { stringifyAppSearch } from "@/lib/router-search";

/**
 * Holds a navigation away from unsaved work until the reader decides. An ended
 * session is never held: the draft waits in the browser for the same account.
 */
export function useLeaveGuard(unsaved: boolean, place: string) {
  const released = useRef(false);
  useEffect(() => {
    released.current = false;
  }, [place]);
  const blocker = useBlocker({
    withResolver: true,
    enableBeforeUnload: () => unsaved && !released.current,
    disabled: !unsaved,
    shouldBlockFn: ({ current, next }) =>
      !released.current &&
      next.pathname !== "/login" &&
      (current.pathname !== next.pathname ||
        stringifyAppSearch(current.search) !== stringifyAppSearch(next.search)),
  });
  return {
    held: blocker.status === "blocked",
    stay: () => blocker.reset?.(),
    leave: () => blocker.proceed?.(),
    release() {
      released.current = true;
    },
  };
}
