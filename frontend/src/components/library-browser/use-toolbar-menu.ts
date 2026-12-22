import { useRef, useState } from "react";

export type ToolbarMenu = ReturnType<typeof useToolbarMenu>;

/**
 * One menu shared by both toolbars, so it stays open when a folder swaps one for
 * the other. Closing it returns focus to its `opener`.
 */
export function useToolbarMenu() {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLElement | null>(null);
  return {
    open,
    setOpen,
    opener,
    openFrom(target: EventTarget | null) {
      opener.current = target instanceof HTMLElement ? target : null;
      setOpen(true);
    },
    toggleFrom(target: HTMLElement) {
      opener.current = target;
      setOpen(!open);
    },
  };
}
