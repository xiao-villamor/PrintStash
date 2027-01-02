/** The same object options travel through plate edits, project replay and the slice request. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import { aSlice, sliceDefaults, sliceProfile } from "@/test-support/slicing";
import type { FilamentSlot, ObjectOptions } from "@/types/slicing";
import { atPose, origin } from "../placement";
import {
  activePlate,
  addPlate,
  changePlate,
  changeProcess,
  createBook,
  dropPlate,
  snapshot,
  switchPlate,
} from "../plate-book";
import { canStep, editBook, paletteFits, transferPart } from "../plate-edits";

const source = { name: "Part.stl", positions: boxSoup([-10, -10, 0], [10, 10, 20]), file: null };
const { bed } = sliceProfile;
const slots: FilamentSlot[] = ["#229944", "#3377EE"].map((color) => ({
  profile_id: sliceProfile.id,
  profile_sha256: sliceProfile.sha256,
  color,
}));
const options: ObjectOptions = {
  filament: 2,
  overrides: { wall_loops: 4 },
  supports: [{ first: 4, last: 8, mode: "block" }],
  colors: [{ first: 0, last: 2, filament: 1 }],
  modifiers: [
    {
      kind: "modifier",
      width: 4,
      depth: 4,
      height: 4,
      x: 1,
      y: 0,
      z: 10,
      overrides: { sparse_infill_density: 55 },
    },
  ],
};
const piece = atPose(source, { ...origin, x: 8, ...options });
const plain = createBook([{ number: 1, items: [atPose(source, origin)] }], sliceDefaults, null);
const marked = createBook([{ number: 1, items: [piece] }], sliceDefaults, null);
const prepared = { ...plain, filaments: slots };
const shared = addPlate({ ...marked, filaments: slots }, "new");

describe("Part edits", () => {
  it("protects colors used by support interfaces on another plate", () => {
    const painted = editBook(plain, { kind: "palette", filaments: slots });
    const second = changePlate(addPlate(painted, "new"), {
      settings: {
        ...sliceDefaults,
        enable_support: true,
        expert: { support_interface_filament: 2 },
      },
    });
    const initial = switchPlate(second, 1);
    expect(paletteFits(initial, 1)).toBe(false);
    expect(paletteFits(initial, 2)).toBe(true);
    expect(canStep(initial, "undo")).toBe(false);
    expect(editBook(initial, { kind: "palette", filaments: [slots[0]] })).toBe(initial);
  });
  it("keeps inactive expert settings during a process change", () => {
    const advanced = changePlate(plain, {
      settings: { ...sliceDefaults, expert: { ironing_type: "top", ironing_flow: 33 } },
    });
    const altered = changeProcess(addPlate(advanced, "new"), sliceDefaults, {
      ...sliceDefaults,
      layer_height: 0.16,
    });
    expect(snapshot(altered).other_plates[0].settings.expert).toEqual({
      ironing_type: "top",
      ironing_flow: 33,
    });
    expect(snapshot(altered).settings.expert).toBeUndefined();
  });
  it("keeps painted options across every transform", () => {
    let book = editBook(marked, { kind: "pose", pose: origin });
    expect(snapshot(book).objects).toEqual([{ ...origin, ...options, source: 0 }]);
    book = editBook(book, { kind: "pose", pose: { ...origin, rx: 90, scale: 130, y: 5 } });
    expect(snapshot(book).objects[0]).toMatchObject({ ...options, rx: 90, scale: 130, y: 5 });
    expect(snapshot(editBook(book, { kind: "orient", bed })).objects[0]).toMatchObject(options);
  });
  it("restores a sparse edit with one undo", () => {
    const painted = { ...marked, filaments: slots };
    const changed = editBook(painted, {
      kind: "object",
      changes: { overrides: { wall_loops: 7 } },
    });
    const undone = editBook(changed, { kind: "undo" });
    expect(snapshot(changed).objects[0]).toMatchObject({
      ...options,
      overrides: { wall_loops: 7 },
    });
    expect(snapshot(undone)).toEqual(snapshot(painted));
    expect(snapshot(editBook(undone, { kind: "redo" }))).toEqual(snapshot(changed));
  });
  it("isolates a duplicate from later object changes", () => {
    const copy = editBook(marked, { kind: "duplicate", bed });
    const changed = editBook(copy, {
      kind: "object",
      changes: {
        filament: 1,
        overrides: { wall_loops: 5 },
        supports: [],
        colors: [],
        modifiers: [],
      },
    });
    const [original, duplicate] = snapshot(editBook(changed, { kind: "arrange", bed })).objects;
    expect(original).toMatchObject(options);
    expect(duplicate).toEqual({
      ...origin,
      x: duplicate.x,
      y: duplicate.y,
      source: 0,
      overrides: { wall_loops: 5 },
    });
  });
  it("moves the marked part through a paired transfer", () => {
    const two = editBook(switchPlate(shared, 1), { kind: "duplicate", bed });
    const moved = transferPart(two, 2, sliceProfile)!;
    expect(snapshot(moved).objects[1]).toMatchObject(options);
    expect(snapshot(moved).filaments).toEqual(slots);
    expect(snapshot(editBook(moved, { kind: "undo" })).other_plates[0].objects).toEqual(
      snapshot(two).objects,
    );
  });
  it("omits cleared options from a plain STL request", () => {
    const cleared = editBook(marked, {
      kind: "object",
      changes: { filament: 1, overrides: {}, supports: [], colors: [], modifiers: [] },
    });
    expect(snapshot(cleared)).toEqual({
      plate_number: 1,
      objects: [{ ...origin, x: 8, source: 0 }],
      settings: sliceDefaults,
      other_plates: [],
      files: [],
    });
  });
  it("refuses to paint beyond the triangle count", () => {
    const next = editBook(marked, {
      kind: "object",
      changes: { supports: [{ first: 10, last: 12, mode: "enforce" }] },
    });
    expect(snapshot(next)).toEqual(snapshot(marked));
    expect(activePlate(next).history.issue).toBe("paintLimit");
  });
  it("restores imported source indices without local files", () => {
    const parts = [4, 2].map((partIndex) => atPose({ ...source, partIndex }, origin));
    const project = createBook([{ number: 1, items: parts }], sliceDefaults, null);
    expect(snapshot(project).objects.map((item) => item.source)).toEqual([4, 2]);
    const removed = editBook(project, { kind: "remove" });
    expect(snapshot(removed).objects[0].source).toBe(2);
    expect(snapshot(editBook(removed, { kind: "remove" }))).toEqual(snapshot(removed));
  });
});

describe("Project palette", () => {
  it("restores a shared palette with its saved plate", () => {
    const replay = aSlice();
    replay.plan.configuration = {
      ...replay.plan.configuration,
      filaments: slots,
      objects: [{ source: 0, ...piece.pose }],
    };
    const restored = createBook([{ number: 1, items: [piece] }], sliceDefaults, replay);
    expect(snapshot(restored).filaments).toEqual(slots);
    expect(snapshot(restored).objects[0]).toMatchObject(options);
  });
  it("updates the palette across plate operations", () => {
    const reviewed = changePlate(switchPlate(changePlate(shared, { request: "second" }), 1), {
      request: "first",
    });
    const changed = editBook(reviewed, {
      kind: "palette",
      filaments: [...slots, { ...slots[1], color: "#AA8833" }],
    });
    expect(changed.plates.map((plate) => plate.request)).toEqual([null, null]);
    expect(snapshot(dropPlate(addPlate(changed, "copy"))).filaments?.[2].color).toBe("#AA8833");
  });
  it("protects a slot still assigned on another plate", () => {
    const copy = editBook(addPlate(editBook(plain, { kind: "palette", filaments: slots }), "new"), {
      kind: "object",
      changes: { colors: [{ first: 3, last: 4, filament: 2 }] },
    });
    const first = switchPlate(copy, 1);
    expect(canStep(first, "undo")).toBe(false);
    expect(editBook(first, { kind: "undo" })).toBe(first);
    expect(editBook(first, { kind: "palette", filaments: [] })).toBe(first);
    expect(canStep(switchPlate(editBook(copy, { kind: "undo" }), 1), "undo")).toBe(true);
  });
  it("prevents historical color references after palette removal", () => {
    const painted = editBook(addPlate(prepared, "new"), {
      kind: "object",
      changes: { filament: 2 },
    });
    const cleared = editBook(painted, { kind: "object", changes: { filament: 1 } });
    const removed = editBook(switchPlate(cleared, 1), { kind: "palette", filaments: [] });
    const second = switchPlate(removed, 2);
    expect(canStep(second, "undo")).toBe(false);
    expect(editBook(second, { kind: "undo" })).toBe(second);
    expect(canStep(switchPlate(editBook(removed, { kind: "undo" }), 2), "undo")).toBe(true);
  });
  it("undoes an unused palette edit in order", () => {
    const recolored = slots.map((slot, i) => (i === 1 ? { ...slot, color: "#DD5588" } : slot));
    const changed = editBook(editBook(plain, { kind: "palette", filaments: slots }), {
      kind: "palette",
      filaments: recolored,
    });
    expect(snapshot(changed).filaments).toEqual(recolored);
    const previous = editBook(changed, { kind: "undo" });
    expect(snapshot(previous)).toEqual(snapshot(prepared));
    expect(snapshot(editBook(previous, { kind: "redo" }))).toEqual(snapshot(changed));
    expect(snapshot(editBook(previous, { kind: "undo" }))).toEqual(snapshot(plain));
  });
});
