import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { libraryReadingSelector } from "@/features/library/reading-position";
import { OUTLINER_KEYBOARD_ROW } from "@/lib/keyboard-commands";
import { InspectorWillMoveEvent } from "@/components/use-inspector-motion";

type InspectorFocusTarget = "details" | "collections";
type InspectorIntent = { id: number; open: boolean; focusTarget: InspectorFocusTarget };
// Back may remount the Library. Retain only the selection for each recent history entry.
const libraryInspectorIntents = new Map<string, InspectorIntent>();

/** The active Library entry owns selection. Cards choose a Model, while
 * the header and shortcut share the same toggle and availability decision. */
export function useLibraryInspector({
  scope,
  enabled,
  firstModelId,
  content,
}: {
  scope: string;
  enabled: boolean;
  firstModelId: number | undefined;
  content: RefObject<HTMLElement | null>;
}) {
  const [inspectorState, setInspectorState] = useState<{
    scope: string;
    intent: InspectorIntent;
  } | null>(null);
  const intent =
    inspectorState?.scope === scope ? inspectorState.intent : libraryInspectorIntents.get(scope);
  const available = enabled && (firstModelId !== undefined || intent?.open === true);
  const open = available && intent?.open === true;
  const restoreFrame = useRef<number | null>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const setInspector = useCallback(
    (intent: InspectorIntent) => {
      if (intent.open !== (libraryInspectorIntents.get(scope)?.open ?? false))
        content.current?.dispatchEvent(
          new InspectorWillMoveEvent(intent.open ? "opening" : "closing"),
        );
      libraryInspectorIntents.set(scope, intent);
      while (libraryInspectorIntents.size > 20)
        libraryInspectorIntents.delete(libraryInspectorIntents.keys().next().value!);
      setInspectorState({ scope, intent });
    },
    [content, scope],
  );
  const inspectModel = useCallback(
    (id: number, opener: HTMLElement | null, focusTarget: InspectorFocusTarget = "details") => {
      openerRef.current = opener;
      setInspector({ id, open: true, focusTarget });
    },
    [setInspector],
  );
  // A queued restoration must not steal focus on the next page.
  useLayoutEffect(
    () => () => {
      if (restoreFrame.current !== null) cancelAnimationFrame(restoreFrame.current);
    },
    [scope],
  );

  const closeInspector = useCallback(() => {
    if (intent) setInspector({ ...intent, open: false });
    if (restoreFrame.current !== null) cancelAnimationFrame(restoreFrame.current);
    restoreFrame.current = requestAnimationFrame(() => {
      restoreFrame.current = null;
      if (libraryInspectorIntents.get(scope)?.open) return;
      if (document.activeElement?.closest(`${OUTLINER_KEYBOARD_ROW}, [data-shell-panel-search]`))
        return;
      const opener = openerRef.current;
      const main = content.current;
      if (
        opener?.isConnected &&
        opener !== document.body &&
        opener !== main &&
        !opener.closest("[inert]") &&
        opener.getClientRects().length > 0
      ) {
        opener.focus({ preventScroll: true });
        return;
      }
      // Reflow can replace a card's DOM node while the inspector is open.
      const card = intent
        ? main?.querySelector<HTMLElement>(libraryReadingSelector(`/models/${intent.id}`))
        : null;
      const control =
        card ?? document.querySelector<HTMLButtonElement>('button[aria-controls="model-drawer"]');
      control?.focus({ preventScroll: true });
    });
  }, [content, intent, scope, setInspector]);
  const toggleInspector = useCallback(
    (source: Element | null = document.activeElement) => {
      if (!available) return;
      if (open) closeInspector();
      else {
        const id = intent?.id ?? firstModelId;
        if (id !== undefined) {
          inspectModel(
            id,
            source instanceof HTMLElement ? source : null,
            source?.closest(OUTLINER_KEYBOARD_ROW) ? "collections" : "details",
          );
        }
      }
    },
    [available, open, intent, firstModelId, closeInspector, inspectModel],
  );

  return { intent, available, open, inspectModel, closeInspector, toggleInspector };
}
