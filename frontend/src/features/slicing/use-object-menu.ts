import { useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { isPlateDragging } from "./plate-gestures";
import type { EditPlate, Plate } from "./plate-state";

interface Point {
  x: number;
  y: number;
}

export function useObjectMenu(layout: Plate, edit: (action: EditPlate) => void, blocked: boolean) {
  const opener = useRef<HTMLElement>(null);
  const [target, setTarget] = useState<Plate | null>(null);
  const [point, setPoint] = useState<Point | null>(null);
  const { items, selected } = layout;
  const open = !blocked && target?.items === items && target.selected === selected;
  if (target && !open) setTarget(null);

  function show(index: number, anchor: HTMLElement, location?: Point) {
    if (blocked || isPlateDragging() || !items[index]) return;
    if (index !== selected) edit({ kind: "select", index });
    opener.current = anchor;
    if (location) setPoint(location);
    else {
      const rect = anchor.getBoundingClientRect();
      setPoint({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 });
    }
    setTarget({ items, selected: index });
  }

  function trigger(index: number, row = false) {
    if (blocked) return {};
    return {
      "aria-keyshortcuts": "Shift+F10",
      onKeyDown(event: KeyboardEvent<HTMLElement>) {
        if (event.key !== "ContextMenu" && !(event.key === "F10" && event.shiftKey)) return;
        event.preventDefault();
        if (!event.repeat) show(index, event.currentTarget);
      },
      onContextMenu: row
        ? (event: MouseEvent<HTMLElement>) => {
            event.preventDefault();
            const { clientX: x, clientY: y } = event;
            show(index, event.currentTarget, x || y ? { x, y } : undefined);
          }
        : undefined,
    };
  }
  function change(next: boolean) {
    if (!next) setTarget(null);
  }
  return { open, point, opener, number: selected + 1, blocked, show, trigger, change };
}

export type ObjectMenuState = ReturnType<typeof useObjectMenu>;
