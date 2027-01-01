import { autoOrient } from "./orientation";
import { changeOptions, transformPose, validOptions } from "./part-options";
import type { FilamentSlot, ObjectOptions, Pose, SliceObject } from "@/types/slicing";
import {
  arrange,
  inspectPlate,
  atPose,
  maxObjects,
  maxTriangles,
  triangleCount,
  validPose,
  type Piece,
  type PrintableBed,
} from "./placement";

export interface Plate {
  items: Piece[];
  selected: number;
}

interface Checkpoint extends Plate {
  transfer?: symbol;
  palette?: { before: FilamentSlot[] | undefined; after: FilamentSlot[] | undefined };
}

export interface PlateHistory {
  present: Plate;
  past: Checkpoint[];
  future: Checkpoint[];
  issue: "paintLimit" | "arrangeFailed" | "tooMany" | "invalidPose" | "orientationFailed" | null;
}

export type EditPlate =
  | { kind: "select"; index: number }
  | { kind: "object"; changes: ObjectOptions }
  | { kind: "paintLimit" }
  | { kind: "pose"; pose: Pose; index?: number }
  | { kind: "remove" | "undo" | "redo" }
  | { kind: "duplicate" | "arrange" | "orient"; bed: PrintableBed }
  | { kind: "add" | "receive"; piece: Piece; bed: PrintableBed };

export function plateHistory(items: Piece[]): PlateHistory {
  if (
    !items.length ||
    items.length > maxObjects ||
    triangleCount(items) > maxTriangles ||
    !items.some((item) => !item.source.file) ||
    !items.every((item) => validOptions(item.pose, item.source.positions.length / 9))
  )
    throw new RangeError("slicing_invalid_plate");
  return { present: { items, selected: 0 }, past: [], future: [], issue: null };
}

export function canRemove({ items, selected }: Plate) {
  return items.some((item, index) => !item.source.file && index !== selected);
}

function commit({ present, past }: PlateHistory, items: Piece[], selected: number): PlateHistory {
  const sources = new Set(items.map((item) => item.source));
  const history = [...past, present].slice(-25);
  for (let i = history.length - 1; i >= 0; i--) {
    for (const item of history[i].items) sources.add(item.source);
    const count = Array.from(sources).reduce((sum, source) => sum + source.positions.length / 9, 0);
    if (count > maxTriangles * 2) {
      history.splice(0, i + 1);
      break;
    }
  }
  return { present: { items, selected }, past: history, future: [], issue: null };
}

export function recordPalette(
  state: PlateHistory,
  before: FilamentSlot[] | undefined,
  after: FilamentSlot[] | undefined,
): PlateHistory {
  const { present } = state;
  const next = commit(state, present.items, present.selected);
  next.past[next.past.length - 1] = { ...present, palette: { before, after } };
  return next;
}

export function editPlate(state: PlateHistory, edit: EditPlate): PlateHistory {
  const { present, past, future } = state;
  const { items } = present;
  const selected = edit.kind === "pose" ? (edit.index ?? present.selected) : present.selected;
  const current = items[selected];
  switch (edit.kind) {
    case "select":
      return items[edit.index]
        ? { ...state, present: { items, selected: edit.index }, issue: null }
        : state;
    case "undo":
    case "redo": {
      const undo = edit.kind === "undo";
      const target = undo ? past.at(-1) : future[0];
      if (!target) return state;
      const { transfer, palette, ...restored } = target;
      const checkpoint = transfer
        ? { ...present, transfer }
        : palette
          ? { ...present, palette }
          : present;
      return {
        present: restored,
        past: undo ? past.slice(0, -1) : [...past, checkpoint],
        future: undo ? [checkpoint, ...future] : future.slice(1),
        issue: null,
      };
    }
    case "orient": {
      const pose = autoOrient(current, edit.bed);
      return pose
        ? editPlate(state, { kind: "pose", pose })
        : { ...state, issue: "orientationFailed" };
    }
    case "paintLimit":
      return { ...state, issue: "paintLimit" };
    case "object": {
      const pose = changeOptions(current.pose, edit.changes);
      if (!validOptions(pose, current.source.positions.length / 9))
        return { ...state, issue: "paintLimit" };
      return commit(
        state,
        items.map((item, i) => (i === selected ? { ...item, pose } : item)),
        selected,
      );
    }
    case "pose": {
      if (!current) return state;
      const pose = transformPose(current.pose, edit.pose);
      if (!validPose(pose)) return { ...state, issue: "invalidPose" };
      const { rx, ry, rz, x, y, scale } = current.pose;
      const moved = pose.rx === rx && pose.ry === ry && pose.rz === rz && pose.scale === scale;
      if (moved && pose.x === x && pose.y === y) return { ...state, issue: null };
      const next = moved ? { ...current, pose } : atPose(current.source, pose);
      return commit(
        state,
        items.map((item, i) => (i === selected ? next : item)),
        selected,
      );
    }
    case "remove": {
      if (!canRemove(present)) return state;
      return commit(
        state,
        items.filter((_, index) => index !== selected),
        Math.min(selected, items.length - 2),
      );
    }
    case "arrange":
    case "duplicate":
    case "receive":
    case "add": {
      const proposed =
        edit.kind === "arrange" ? items : [...items, "piece" in edit ? edit.piece : current];
      if (proposed.length > maxObjects || triangleCount(proposed) > maxTriangles)
        return { ...state, issue: "tooMany" };
      const result =
        edit.kind === "receive" && !inspectPlate(proposed, edit.bed)
          ? proposed
          : arrange(proposed, edit.bed);
      if (!result) return { ...state, issue: "arrangeFailed" };
      return commit(state, result, edit.kind === "arrange" ? selected : result.length - 1);
    }
  }
}

export function sliceObjects(items: Piece[], files: File[] = []) {
  const objects = items.map(({ source: { file, partIndex }, pose }): SliceObject => {
    if (!file) return { ...pose, source: partIndex ?? 0 };
    const index = files.indexOf(file);
    return { ...pose, source: index < 0 ? files.push(file) : index + 1 };
  });
  return { files, objects };
}
