import { useEffect, useEffectEvent } from "react";
import { flushSync } from "react-dom";
import { isTypingTarget, keyboardOverlayOpen } from "@/lib/keyboard-commands";
import type { Pose } from "@/types/slicing";
import type { Tool, View } from "./plate";
import type { EditPlate } from "./plate-state";
import { isPlateDragging } from "./plate-gestures";

interface Shortcuts {
  pose: Pose;
  tool: Tool | null;
  toggle: (tool: Tool | null) => void;
  view: (name: View) => void;
  edit: (action: EditPlate) => void;
  duplicate: () => void;
  arrange: () => void;
  orient: () => void;
}

export function useWorkspaceShortcuts(
  preparing: boolean,
  run: () => void,
  download: (() => void) | null,
) {
  const slice = useEffectEvent(run);
  const keydown = useEffectEvent((event: KeyboardEvent) => {
    if (
      isPlateDragging() ||
      event.defaultPrevented ||
      event.isComposing ||
      event.altKey ||
      event.shiftKey ||
      !(event.ctrlKey || event.metaKey)
    )
      return;
    const key = event.key.toLowerCase();
    if (key === "r" && preparing) {
      event.preventDefault();
      if (event.repeat || keyboardOverlayOpen()) return;
      const field = event.target;
      if (field instanceof HTMLElement && isTypingTarget(field)) {
        flushSync(() => field.blur());
      }
      slice();
    } else if (key === "g" && download && !keyboardOverlayOpen() && !isTypingTarget(event.target)) {
      event.preventDefault();
      if (!event.repeat) download();
    } else return;
    event.stopImmediatePropagation();
  });
  useEffect(() => {
    window.addEventListener("keydown", keydown, true);
    return () => window.removeEventListener("keydown", keydown, true);
  }, []);
}

export function useShortcuts(active: boolean, actions: Shortcuts) {
  const keydown = useEffectEvent((event: KeyboardEvent) => {
    if (
      !active ||
      isPlateDragging() ||
      event.defaultPrevented ||
      event.altKey ||
      event.isComposing ||
      isTypingTarget(event.target) ||
      keyboardOverlayOpen()
    )
      return;
    if (
      event.target instanceof Element &&
      event.target.closest("[role=tab],[role=dialog],[role=listbox],[data-outliner-root]")
    )
      return;
    const { pose, tool, toggle, view, edit, duplicate, arrange } = actions;
    const key = (event.ctrlKey || event.metaKey ? "ctrl+" : "") + event.key.toLowerCase();
    const arrows = new Map<string, [keyof Pose, number]>(
      Object.entries({
        arrowleft: ["x", -1],
        arrowright: ["x", 1],
        arrowup: ["y", 1],
        arrowdown: ["y", -1],
        pageup: ["rz", 45],
        pagedown: ["rz", -45],
      } satisfies Record<string, [keyof Pose, number]>),
    );
    const shortcuts = new Map(
      Object.entries({
        m: () => toggle("translate"),
        r: () => toggle("rotate"),
        s: () => toggle("scale"),
        f: () => toggle("face"),
        "ctrl+2": () => view("bottom"),
        "ctrl+4": () => view("rear"),
        "ctrl+5": () => view("left"),
        "ctrl+6": () => view("right"),
        z: () => view("fit"),
        escape: () => toggle(null),
        a: event.shiftKey ? actions.orient : arrange,
        "+": duplicate,
        "-": () => edit({ kind: "remove" }),
        delete: () => edit({ kind: "remove" }),
        "ctrl+k": duplicate,
        "ctrl+z": () => edit({ kind: event.shiftKey ? "redo" : "undo" }),
        "ctrl+y": () => edit({ kind: "redo" }),
        "ctrl+0": () => view("iso"),
        "ctrl+1": () => view("top"),
        "ctrl+3": () => view("front"),
      }),
    );
    if (key === "escape" && !tool) return;
    const shortcut = shortcuts.get(key);
    const arrow = arrows.get(key);
    if (!shortcut && !arrow) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (arrow) {
      const [axis, step] = arrow;
      const next = pose[axis] + step * (axis === "rz" || event.shiftKey ? 1 : 10);
      edit({ kind: "pose", pose: { ...pose, [axis]: next } });
    } else if (!event.repeat) shortcut?.();
  });
  useEffect(() => {
    if (!active) return;
    window.addEventListener("keydown", keydown, true);
    return () => window.removeEventListener("keydown", keydown, true);
  }, [active]);
}
