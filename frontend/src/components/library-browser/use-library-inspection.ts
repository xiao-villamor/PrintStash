import { useCallback, useState, type CSSProperties } from "react";
import type { LibraryInspectorDock } from "@/components/library-items";
import {
  LIBRARY_INSPECTOR_MAX_WIDTH,
  LIBRARY_INSPECTOR_MIN_WIDTH,
} from "@/components/use-inspector-motion";
import { useLibraryInspector } from "@/components/use-library-inspector";
import { useMediaQuery } from "@/lib/use-media-query";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

const INSPECTOR_WIDTH_KEY = "ps-library-inspector-width";

function storedInspectorWidth() {
  try {
    const width = Number(localStorage.getItem(INSPECTOR_WIDTH_KEY));
    return Number.isSafeInteger(width) &&
      width >= LIBRARY_INSPECTOR_MIN_WIDTH &&
      width <= LIBRARY_INSPECTOR_MAX_WIDTH
      ? width
      : null;
  } catch {
    return null;
  }
}

export type LibraryInspection = ReturnType<typeof useLibraryInspection>;

/**
 * The inspected Model and the dock its pane takes from the grid.
 *
 * The displayed entry stays interactive during background reads; a new
 * destination or authorization revision retires its controls. The fitted dock is
 * published before the pane slides, so settling enables the controls and viewer
 * without applying another grid width. A width that cannot be stored still lasts
 * for the session.
 */
export function useLibraryInspection(
  { entry, snapshot, listing, authority, href }: LibraryResult,
  section: LibraryAddress["section"],
  content: LibrarySurface["content"],
) {
  const inspector = useLibraryInspector({
    scope: `${entry.session}:${entry.key}:${href}`,
    enabled: snapshot?.entry === entry && section === "models" && !authority.authorizationChanged,
    firstModelId: listing.models[0]?.id,
    content,
  });
  const { open } = inspector;
  const coversGrid = useMediaQuery("(max-width: 767px)") && open;
  const [preferredWidth, setPreferredWidth] = useState(storedInspectorWidth);
  const chooseWidth = useCallback((width: number | null) => {
    setPreferredWidth(width);
    try {
      if (width === null) localStorage.removeItem(INSPECTOR_WIDTH_KEY);
      else localStorage.setItem(INSPECTOR_WIDTH_KEY, String(width));
    } catch {}
  }, []);
  const [dock, setDock] = useState<LibraryInspectorDock | null>(null);
  const receiveDock = useCallback((next: LibraryInspectorDock | null) => {
    setDock((previous) =>
      previous?.width === next?.width &&
      previous?.paddingOffset === next?.paddingOffset &&
      previous?.maxWidth === next?.maxWidth
        ? previous
        : next,
    );
  }, []);
  const [motion, setMotion] = useState({ open, moving: open });
  if (motion.open !== open) setMotion({ open, moving: true });
  const settleMotion = useCallback(() => {
    setMotion((current) => (current.moving ? { ...current, moving: false } : current));
  }, []);
  const dockStyle: CSSProperties & {
    "--library-inspector-width"?: string;
    "--library-inspector-padding-offset"?: string;
  } = dock
    ? {
        "--library-inspector-width": `${dock.width}px`,
        "--library-inspector-padding-offset": `${dock.paddingOffset}px`,
      }
    : {};
  return {
    ...inspector,
    coversGrid,
    moving: motion.moving,
    settleMotion,
    dock,
    dockStyle,
    receiveDock,
    preferredWidth,
    chooseWidth,
  };
}
