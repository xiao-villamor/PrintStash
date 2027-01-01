import { useEffect, useEffectEvent } from "react";
import { flushSync } from "react-dom";
import { isTypingTarget, keyboardOverlayOpen } from "@/lib/keyboard-commands";
import type { Pose } from "@/types/slicing";
import type { PartTools } from "./use-part-tools";
import type { Tool, View } from "./plate";
import type { EditPlate } from "./plate-state";
import { isPlateDragging } from "./plate-gestures";

interface Shortcuts {
  pose: Pose;
  parts?: PartTools;
  tool: Tool | null;
  toggle: (tool: Tool | null) => void;
  view: (name: View) => void;
  edit: (action: EditPlate) => void;
  duplicate: () => void;
  arrange: () => void;
  orient: () => void;
}

function overlayOwnsCommand() {
  return (
    keyboardOverlayOpen() ||
    document.querySelector('[role="menu"][data-state="closed"]:not([inert])') !== null
  );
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
      if (event.repeat || overlayOwnsCommand()) return;
      const field = event.target;
      if (field instanceof HTMLElement && isTypingTarget(field)) {
        flushSync(() => field.blur());
      }
      slice();
    } else if (key === "g" && download && !overlayOwnsCommand() && !isTypingTarget(event.target)) {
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

function partShortcut(actions: Shortcuts, key: string, shift: boolean) {
  const { parts, edit, pose } = actions;
  if (!parts?.tab) return false;
  if (key === "escape") {
    parts.setTab(null);
    return true;
  }
  if (parts.tab === "partPaint") return key === "delete" || key === "-";
  if (parts.tab !== "partModifiers") return false;
  const { box, index, surface, setMode } = parts;
  const boxes = pose.modifiers ?? [];
  if (key === "delete" || key === "-") {
    if (box) edit({ kind: "object", changes: { modifiers: boxes.filter((_, i) => i !== index) } });
    return true;
  }
  if (!surface.modifier || !box) return false;
  if (key === "m" || key === "s") {
    setMode(key === "m" ? "translate" : "scale");
    return true;
  }
  const axes = new Map<string, ["x" | "y" | "z", number]>(
    Object.entries({
      arrowleft: ["x", -1],
      arrowright: ["x", 1],
      arrowdown: ["y", -1],
      arrowup: ["y", 1],
      pageup: ["z", 1],
      pagedown: ["z", -1],
    } satisfies Record<string, ["x" | "y" | "z", number]>),
  );
  const delta = axes.get(key);
  if (!delta) return false;
  const [axis, direction] = delta;
  const value = box[axis] + direction * (shift ? 1 : 10);
  const updated = { ...box, [axis]: axis === "z" ? Math.max(box.height / 2, value) : value };
  edit({
    kind: "object",
    changes: { modifiers: boxes.map((v, i) => (i === index ? updated : v)) },
  });
  return true;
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
      event.key !== "Escape" &&
      event.target instanceof Element &&
      event.target.closest("[role=tab],[role=dialog],[role=listbox],[data-outliner-root]")
    )
      return;
    const { pose, tool, toggle, view, edit, duplicate, arrange } = actions;
    const key = (event.ctrlKey || event.metaKey ? "ctrl+" : "") + event.key.toLowerCase();
    if (partShortcut(actions, key, event.shiftKey)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    const arrows = new Map<string, ["x" | "y" | "rz", number]>(
      Object.entries({
        arrowleft: ["x", -1],
        arrowright: ["x", 1],
        arrowup: ["y", 1],
        arrowdown: ["y", -1],
        pageup: ["rz", 45],
        pagedown: ["rz", -45],
      } satisfies Record<string, ["x" | "y" | "rz", number]>),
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
