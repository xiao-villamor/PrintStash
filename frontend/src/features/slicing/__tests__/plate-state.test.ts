/** A plate edit and its selected item are one undoable operation. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { bracketSoup } from "@/test-support/meshes";
import { atPose, origin } from "../placement";
import { plateHistory, editPlate, sliceObjects } from "../plate-state";

const bed = { width: 256, depth: 256, height: 256 };
const item = atPose({ name: "Bracket.stl", positions: bracketSoup(), file: null }, origin);
const start = plateHistory([item]);
const two = editPlate(start, { kind: "duplicate", bed });
const moved = editPlate(two, { kind: "pose", pose: { ...origin, x: 55 } });
const undone = editPlate(moved, { kind: "undo" });

describe("editPlate", () => {
  it("restores the selected object's prior pose", () => {
    expect(undone.present).toEqual(two.present);
    expect(undone.present.selected).toBe(1);
    expect(editPlate(undone, { kind: "redo" }).present).toEqual(moved.present);
  });
  it("moves an unselected mesh in one undoable gesture", () => {
    const pose = { ...two.present.items[0].pose, x: -28, y: 9 };
    const next = editPlate(two, { kind: "pose", index: 0, pose });
    expect(next.present.selected).toBe(0);
    expect(next.present.items[0].pose).toEqual(pose);
    expect(next.present.items[1]).toBe(two.present.items[1]);
    expect(editPlate(next, { kind: "undo" }).present).toEqual(two.present);
  });
  it("ignores a pointer release for an object no longer on the plate", () => {
    expect(editPlate(start, { kind: "pose", index: 1, pose: { ...origin, y: 6 } })).toBe(start);
  });
  it("clears redo after a new edit", () => {
    const changed = editPlate(undone, { kind: "remove" });
    expect(changed.future).toHaveLength(0);
    expect(editPlate(changed, { kind: "redo" })).toBe(changed);
  });
  it("limits plate history to 25 changes", () => {
    const changes = Array.from({ length: 30 }, (_, index) => index + 1);
    const edited = changes.reduce(
      (state, x) => editPlate(state, { kind: "pose", pose: { ...origin, x } }),
      start,
    );
    expect(edited.past).toHaveLength(25);
    expect(edited.past[0].items[0].pose.x).toBe(5);
  });
  it("protects the last object", () => {
    expect(editPlate(start, { kind: "remove" })).toBe(start);
  });
});
describe("sliceObjects", () => {
  it("uploads each added STL once when duplicated", () => {
    const file = new File(["data"], "clip.stl");
    const extra = atPose({ ...item.source, file }, origin);
    const result = sliceObjects([extra, item, extra]);
    expect(result.objects.map((object) => object.source)).toEqual([1, 0, 1]);
    expect(result.files).toEqual([file]);
  });
});
