/** A multi-plate request preserves every layout and sends one selected plate to the engine. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import { aSlice, sliceDefaults, sliceProfile } from "@/test-support/slicing";
import { atPose, origin } from "../placement";
import { editPlate } from "../plate-state";
import {
  activePlate,
  addPlate,
  changePlate,
  createBook,
  clearPrinterSupplies,
  changeProcess,
  dropPlate,
  snapshot,
  switchPlate,
} from "../plate-book";

import { editBook, canStep, transferPart } from "../plate-edits";

const part = atPose(
  { name: "clip.stl", positions: boxSoup([0, 0, 0], [12, 8, 6]), file: null },
  origin,
);
const one = createBook([{ number: 1, items: [part] }], sliceDefaults, null);

describe("Moving a part between plates", () => {
  const ready = addPlate(one, "new");
  const extra = atPose(
    { ...part.source, file: new File(["STL"], "clip-2.stl") },
    { ...origin, x: 30, rz: 45, scale: 70 },
  );
  const first = editPlate(one.plates[0].history, {
    kind: "add",
    bed: sliceProfile.bed,
    piece: extra,
  });
  const prepared = changePlate(switchPlate(changePlate(ready, { request: "second" }), 1), {
    history: first,
    request: "first",
  });
  it("moves a selected part with a single undo across two reviewed plates", () => {
    const moved = transferPart(prepared, 2, sliceProfile);
    expect(moved?.selected).toBe(2);
    expect(moved?.plates.map((p) => p.request)).toEqual([null, null]);
    expect(moved?.plates.map((p) => p.history.present.items.length)).toEqual([1, 2]);
    expect(activePlate(moved!).history.present.selected).toBe(1);
    expect(snapshot(moved!).files).toEqual([extra.source.file]);
    expect(snapshot(moved!).objects[1]).toMatchObject({ source: 1, rz: 45, scale: 70 });
    const undone = editBook(moved!, { kind: "undo" });
    expect(undone.plates.map((p) => p.history.present)).toEqual(
      prepared.plates.map((p) => p.history.present),
    );
    const redone = editBook(switchPlate(undone, 1), { kind: "redo" });
    expect(redone.plates.map((p) => p.history.present)).toEqual(
      moved!.plates.map((p) => p.history.present),
    );
  });
  it("preserves the current placement when the receiving plate is clear", () => {
    const staged = editBook(prepared, { kind: "pose", pose: extra.pose });
    const moved = transferPart(staged, 2, sliceProfile);
    expect(snapshot(moved!).objects[1]).toEqual({ ...extra.pose, source: 1 });
    expect(snapshot(moved!).objects[0]).toEqual({ ...origin, source: 0 });
  });
  it("protects the source on impossible transfers", () => {
    expect(transferPart(ready, 1, sliceProfile)).toBeNull();
    expect(transferPart(prepared, 1, sliceProfile)).toBeNull();
    expect(transferPart(prepared, 7, sliceProfile)).toBeNull();
    const small = { ...sliceProfile, bed: { width: 12, height: 8, depth: 8 } };
    expect(transferPart(prepared, 2, small)).toBeNull();
    expect(prepared.plates.map((p) => p.request)).toEqual(["first", "second"]);
    expect(prepared.plates.map((p) => p.history.present.items.length)).toEqual([2, 1]);
  });
  it("holds a linked undo until the other plate's newer edits are undone", () => {
    const moved = transferPart(prepared, 2, sliceProfile)!;
    const shifted = editBook(moved, { kind: "pose", pose: { ...origin, x: 40 } });
    const source = switchPlate(shifted, 1);
    expect(canStep(source, "undo")).toBe(false);
    expect(editBook(source, { kind: "undo" })).toBe(source);
    expect(canStep(switchPlate(editBook(shifted, { kind: "undo" }), 1), "undo")).toBe(true);
    const removed = dropPlate(shifted);
    expect(canStep(addPlate(removed, "new"), "undo")).toBe(false);
    expect(editBook(removed, { kind: "undo" })).toBe(removed);
  });
});

describe("Plate book", () => {
  it("adds a centered original while preserving the previous layout", () => {
    const history = editPlate(one.plates[0].history, { kind: "pose", pose: { ...origin, x: 31 } });
    const first = changePlate(one, { history, request: "saved" });
    const two = addPlate(first, "new");
    expect(activePlate(two).history.present.items[0].pose.x).toBe(0);
    expect(activePlate(two).request).toBeNull();
    expect(activePlate(switchPlate(two, 1)).history).toBe(history);
    expect(activePlate(switchPlate(two, 1)).request).toBe("saved");
  });
  it("duplicates transforms without copying undo or preview state", () => {
    const history = editPlate(one.plates[0].history, { kind: "pose", pose: { ...origin, rz: 45 } });
    const two = addPlate(changePlate(one, { history, request: "trial" }), "copy");
    expect(activePlate(two).history.present.items[0].pose.rz).toBe(45);
    expect(activePlate(two).history.past).toHaveLength(0);
    expect(activePlate(two).request).toBeNull();
  });
  it("restores independent settings with the original plate numbers", () => {
    const saved = aSlice();
    saved.plan.configuration.plate_number = 3;
    saved.plan.configuration.other_plates = [
      {
        number: 1,
        settings: { ...sliceDefaults, wall_loops: 5 },
        objects: [{ source: 0, ...origin }],
      },
    ];
    const project = createBook(
      [
        { number: 3, items: [part] },
        { number: 1, items: [part] },
      ],
      sliceDefaults,
      saved,
    );
    expect(activePlate(project).request).toBe(saved.id);
    expect(activePlate(switchPlate(project, 1)).settings.wall_loops).toBe(5);
    expect(activePlate(switchPlate(project, 1)).request).toBeNull();
    expect(snapshot(project).other_plates).toEqual(saved.plan.configuration.other_plates);
  });
  it("keeps a single shared file reference when the same extra appears on two plates", () => {
    const file = new File(["stl"], "second.stl");
    const extra = atPose({ ...part.source, file }, { ...origin, x: 30 });
    const mixed = createBook([{ number: 1, items: [part, extra] }], sliceDefaults, null);
    const result = snapshot(addPlate(mixed, "copy"));
    expect(result.files).toEqual([file]);
    expect(result.objects.map((item) => item.source)).toEqual([0, 1]);
    expect(result.other_plates[0].objects.map((item) => item.source)).toEqual([0, 1]);
  });
  it("retains a single active plate after removal without changing earlier numbers", () => {
    const three = addPlate(addPlate(one, "new"), "new");
    const next = dropPlate(switchPlate(three, 2));
    expect(next.plates.map((plate) => plate.number)).toEqual([1, 3]);
    expect(activePlate(next).number).toBe(3);
    expect(activePlate(addPlate(next, "new")).number).toBe(2);
    expect(dropPlate(one)).toBe(one);
    expect(switchPlate(one, 9)).toBe(one);
  });
  it("rebases sibling process settings without touching plate histories", () => {
    const custom = changePlate(one, {
      request: "earlier",
      imported: "Detail",
      settings: { ...sliceDefaults, wall_loops: 6, enable_support: true, seam_position: "nearest" },
    });
    const second = changePlate(addPlate(custom, "new"), { request: "newer" });
    const next = { ...sliceDefaults, wall_loops: 3, initial_layer_speed: 35 };
    const updated = changeProcess(second, sliceDefaults, next);
    expect(updated.plates[0].settings).toEqual({
      ...next,
      wall_loops: 6,
      enable_support: true,
      seam_position: "nearest",
    });
    expect(updated.plates[1].settings).toEqual(next);
    expect(updated.plates.map((p) => p.request)).toEqual([null, null]);
    expect(updated.plates[0].history).toBe(second.plates[0].history);
    expect(updated.plates[1].history).toBe(second.plates[1].history);
    expect(updated.plates[1].imported).toBeNull();
    expect(second.plates[0].settings.initial_layer_speed).toBe(sliceDefaults.initial_layer_speed);
  });
  it("keeps an override through an intermediate preset with the same value", () => {
    const custom = changePlate(one, { settings: { ...sliceDefaults, wall_loops: 5 } });
    const fine = { ...sliceDefaults, wall_loops: 5 };
    const updated = changeProcess(addPlate(custom, "new"), sliceDefaults, fine);
    const first = changePlate(switchPlate(updated, 1), {
      settings: { ...fine, enable_support: true },
    });
    const restored = changeProcess(switchPlate(first, 2), fine, sliceDefaults);
    expect(restored.plates[0].settings).toEqual({
      ...sliceDefaults,
      wall_loops: 5,
      enable_support: true,
    });
    expect(restored.plates[1].settings).toEqual(sliceDefaults);
  });
  it("clears retained settings on an explicit process reset", () => {
    const custom = changePlate(one, {
      settings: { ...sliceDefaults, wall_loops: 5, enable_support: true },
    });
    const fine = { ...sliceDefaults, wall_loops: 5 };
    const updated = changeProcess(addPlate(custom, "new"), sliceDefaults, fine);
    const first = changePlate(switchPlate(updated, 1), { settings: fine });
    const restored = changeProcess(switchPlate(first, 2), fine, sliceDefaults);
    expect(restored.plates[0].settings).toEqual(sliceDefaults);
  });
  it("limits the number of plates before allocating another layout", () => {
    const full = Array.from({ length: 15 }).reduce<typeof one>(
      (book) => addPlate(book, "new"),
      one,
    );
    expect(full.plates).toHaveLength(16);
    expect(addPlate(full, "new")).toBe(full);
  });
});

describe("Printer supplies", () => {
  it("prevents undo from assigning another printer’s feeds", () => {
    const first = {
      profile_id: sliceProfile.id,
      profile_sha256: sliceProfile.sha256,
      color: "#996633",
    };
    const cost = { ...first, color: "#CCEE00", supply: { filament_profile_id: 12 } };
    const red = { ...first, color: "#FF0033", supply: { feed_id: "tray:1", spool_id: null } };
    const blue = { ...first, color: "#2233FF", supply: { feed_id: "tray:2", spool_id: 91 } };
    const withRed = editBook(one, { kind: "palette", filaments: [first, red, cost] });
    const second = addPlate(withRed, "copy");
    const withBlue = editBook(second, { kind: "palette", filaments: [first, blue, cost] });
    const undone = editBook(withBlue, { kind: "undo" });
    const clean = clearPrinterSupplies(undone);
    expect(clean.filaments).toEqual([first, { ...first, color: red.color }, cost]);
    expect(undone.filaments?.[1]).toEqual(red);
    expect(canStep(clean, "redo")).toBe(true);
    const redone = editBook(clean, { kind: "redo" });
    expect(redone.filaments).toEqual([first, { ...first, color: blue.color }, cost]);
    const back = editBook(redone, { kind: "undo" });
    const prior = switchPlate(back, 1);
    expect(canStep(prior, "undo")).toBe(true);
    const base = editBook(prior, { kind: "undo" });
    expect(base.filaments).toBeUndefined();
    expect(editBook(base, { kind: "redo" }).filaments).toEqual(clean.filaments);
    expect(activePlate(base).history.present.items).toEqual([part]);
  });
});
