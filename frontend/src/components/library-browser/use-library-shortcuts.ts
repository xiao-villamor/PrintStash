import { useEffect } from "react";
import { libraryEntryControl } from "@/features/library/reading-position";
import { isTypingTarget, keyboardOverlayOpen, modalOverlayOpen } from "@/lib/keyboard-commands";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibrarySelection } from "./use-library-selection";
import type { LibrarySurface } from "./use-library-surface";

function focusFirstVisibleCard(results: HTMLElement): boolean {
  const bounds = results.getBoundingClientRect();
  const controls = Array.from(results.querySelectorAll<HTMLElement>("[data-library-key]"))
    .map(libraryEntryControl)
    .filter((control) => control !== null);
  const firstVisible = controls.find((control) => {
    const rect = control.getBoundingClientRect();
    return rect.height > 0 && rect.top < bounds.bottom && rect.bottom > bounds.top;
  });
  const target = firstVisible ?? controls[0];
  target?.focus();
  return target !== undefined;
}

/** Ctrl+Alt+B toggles the details, G goes to the gallery, S selects, Escape steps back. */
export function useLibraryShortcuts(
  content: LibrarySurface["content"],
  { available, open, toggleInspector, closeInspector }: LibraryInspection,
  { active: selecting, start, clear }: LibrarySelection,
  canSelect: boolean,
) {
  useEffect(() => {
    function onShortcut(event: KeyboardEvent) {
      if (
        event.repeat ||
        event.defaultPrevented ||
        event.isComposing ||
        event.getModifierState("AltGraph") ||
        modalOverlayOpen()
      )
        return;
      const command = event.metaKey || event.ctrlKey;
      if (command && event.altKey && !event.shiftKey && event.code === "KeyB") {
        if (available) {
          event.preventDefault();
          toggleInspector();
        }
        return;
      }
      if (keyboardOverlayOpen() || isTypingTarget(event.target)) return;
      const plain = !command && !event.altKey;
      const key = event.key.toLowerCase();
      if (key === "g" && plain && !event.shiftKey) {
        if (content.current && focusFirstVisibleCard(content.current)) event.preventDefault();
      } else if (key === "s" && plain && canSelect) {
        event.preventDefault();
        start();
      } else if (event.key === "Escape" && open) {
        event.preventDefault();
        closeInspector();
      } else if (event.key === "Escape" && selecting) {
        event.preventDefault();
        clear();
      }
    }
    window.addEventListener("keydown", onShortcut);
    return () => window.removeEventListener("keydown", onShortcut);
  }, [
    canSelect,
    clear,
    start,
    selecting,
    available,
    open,
    toggleInspector,
    closeInspector,
    content,
  ]);
}
