import { createContext, useContext, useRef, type RefObject } from "react";

export type SavedViewsMenu = { kind: "rail" } | { kind: "sidebar"; anchor: HTMLElement };

type WorkspacePosition = "dock" | "rail";
interface NavigationShellState {
  workspaceTriggers?: Record<WorkspacePosition, RefObject<HTMLButtonElement | null>>;
  inspectorHost: HTMLDivElement | null;
  attachInspector: (node: HTMLDivElement | null) => void;
  savedViewsMenu: SavedViewsMenu | null;
  savedViewsHost: HTMLDivElement | null;
  savedViewsAvailable: boolean;
  attachSavedViews: (node: HTMLDivElement | null) => void;
  setSavedViewsAvailable: (available: boolean) => void;
  requestSavedViews: (anchor?: HTMLElement) => void;
  closeSavedViews: () => void;
}

export const NavigationShellContext = createContext<NavigationShellState>({
  inspectorHost: null,
  attachInspector: () => {},
  savedViewsMenu: null,
  savedViewsHost: null,
  savedViewsAvailable: false,
  attachSavedViews: () => {},
  setSavedViewsAvailable: () => {},
  requestSavedViews: () => {},
  closeSavedViews: () => {},
});

export function useNavigationShell() {
  return useContext(NavigationShellContext);
}

/** When the menu closes because its navigation bar disappeared, restore
 * focus to the same control on the newly visible bar. */
export function useWorkspaceTrigger(position: WorkspacePosition, setOpen: (open: boolean) => void) {
  const { workspaceTriggers } = useNavigationShell();
  const standalone = useRef<HTMLButtonElement>(null);
  const ref = workspaceTriggers?.[position] ?? standalone;
  const alternate = workspaceTriggers?.[position === "dock" ? "rail" : "dock"];
  function onOpenChange(open: boolean) {
    if (!open && alternate?.current?.getClientRects().length) alternate.current.focus();
    setOpen(open);
  }
  return { ref, onOpenChange };
}
