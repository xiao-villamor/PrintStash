import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { NavigationShellContext, type SavedViewsRequest } from "./navigation-shell";

/** Keep navigation controls connected across workspace layouts and routes. */
export function NavigationShellProvider({ children }: { children: ReactNode }) {
  const dock = useRef<HTMLButtonElement>(null);
  const rail = useRef<HTMLButtonElement>(null);
  const [savedViewsRequest, setRequested] = useState<SavedViewsRequest | null>(null);
  const [savedViewsOpen, setSavedViewsOpen] = useState(false);
  const [savedViewsHost, attachSavedViews] = useState<HTMLDivElement | null>(null);
  const [savedViewsAvailable, setSavedViewsAvailable] = useState(false);
  const requestSavedViews = useCallback((anchor?: HTMLElement) => {
    setRequested((current) => {
      if (!anchor) return { kind: "rail" };
      if (current?.kind === "sidebar" && current.anchor === anchor) return null;
      return { kind: "sidebar", anchor };
    });
  }, []);
  const consumeSavedViewsRequest = useCallback(() => setRequested(null), []);
  const value = useMemo(
    () => ({
      workspaceTriggers: { dock, rail },
      savedViewsRequest,
      savedViewsOpen,
      savedViewsHost,
      savedViewsAvailable,
      attachSavedViews,
      setSavedViewsAvailable,
      requestSavedViews,
      consumeSavedViewsRequest,
      setSavedViewsOpen,
    }),
    [
      savedViewsRequest,
      savedViewsOpen,
      savedViewsHost,
      savedViewsAvailable,
      requestSavedViews,
      consumeSavedViewsRequest,
    ],
  );
  return (
    <NavigationShellContext.Provider value={value}>{children}</NavigationShellContext.Provider>
  );
}
