import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { useCollectionsPane } from "./collections-pane-context";
import { NavigationShellContext, type SavedViewsMenu } from "./navigation-shell";

/** Keep navigation controls connected across workspace layouts and routes. */
export function NavigationShellProvider({
  children,
  pathname = "/",
}: {
  children: ReactNode;
  pathname?: string;
}) {
  const dock = useRef<HTMLButtonElement>(null);
  const rail = useRef<HTMLButtonElement>(null);
  const pane = useCollectionsPane();
  const [menu, setMenu] = useState<SavedViewsMenu | { kind: "pending"; pathname: string } | null>(
    null,
  );
  const [inspectorHost, attachInspector] = useState<HTMLDivElement | null>(null);
  const [savedViewsHost, attachSavedViews] = useState<HTMLDivElement | null>(null);
  const [savedViewsAvailable, setSavedViewsAvailable] = useState(false);
  // Navigation can precede the Library portal. Only the destination visit
  // may claim that request, and the mounted selector owns its lifetime.
  if (menu?.kind === "pending") {
    if (pathname === "/" && savedViewsAvailable) setMenu({ kind: "rail" });
    else if (pathname !== menu.pathname)
      setMenu(pathname === "/" ? { kind: "pending", pathname } : null);
  } else if (
    menu &&
    (!savedViewsAvailable ||
      pathname !== "/" ||
      (menu.kind === "sidebar" && (!pane?.open || pane.mode !== "views")))
  ) {
    setMenu(null);
  }
  const savedViewsMenu = menu?.kind === "pending" ? null : menu;
  const requestSavedViews = useCallback(
    (anchor?: HTMLElement) => {
      setMenu((current) => {
        if (!savedViewsAvailable || pathname !== "/") return { kind: "pending", pathname };
        if (!anchor) return { kind: "rail" };
        if (current?.kind === "sidebar" && current.anchor === anchor) return null;
        return { kind: "sidebar", anchor };
      });
    },
    [pathname, savedViewsAvailable],
  );
  const closeSavedViews = useCallback(() => setMenu(null), []);
  const value = useMemo(
    () => ({
      workspaceTriggers: { dock, rail },
      inspectorHost,
      attachInspector,
      savedViewsMenu,
      savedViewsHost,
      savedViewsAvailable,
      attachSavedViews,
      setSavedViewsAvailable,
      requestSavedViews,
      closeSavedViews,
    }),
    [
      inspectorHost,
      savedViewsMenu,
      savedViewsHost,
      savedViewsAvailable,
      requestSavedViews,
      closeSavedViews,
    ],
  );
  return (
    <NavigationShellContext.Provider value={value}>{children}</NavigationShellContext.Provider>
  );
}
