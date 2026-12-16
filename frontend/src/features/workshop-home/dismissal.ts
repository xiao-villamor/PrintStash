import { useCallback, useSyncExternalStore } from "react";

const CHANGE_EVENT = "printstash:home-dismissal-changed";
// When browser storage is blocked, a dismissal holds for the page session.
const sessionDismissals = new Set<string>();

/** The Home guides a viewer can put away, one choice per account and browser. */
export type HomeGuide = "setup" | "welcome";

const storageKey = (guide: HomeGuide, userId: number) =>
  `printstash.home.${guide}.dismissed.${userId}`;

function isDismissed(key: string | null): boolean {
  if (key === null) return false;
  if (sessionDismissals.has(key)) return true;
  try {
    return localStorage.getItem(key) === "true";
  } catch {
    return false;
  }
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(CHANGE_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function useHomeDismissal(guide: HomeGuide, userId: number | undefined) {
  const key = userId === undefined ? null : storageKey(guide, userId);
  const dismissed = useSyncExternalStore(
    subscribe,
    () => isDismissed(key),
    () => false,
  );
  const dismiss = useCallback(() => {
    if (key === null) return;
    try {
      localStorage.setItem(key, "true");
    } catch {
      sessionDismissals.add(key);
    }
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, [key]);
  return { dismissed, dismiss };
}
