/** Slots stand under the unit an operator finds them in, in the order it numbers them. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  externalSpoolLabel,
  groupSlots,
  loadedSlotName,
  reportedSlots,
} from "@/features/printers/slot-banks";
import { aMaterialSlot } from "@/test-support/factories";

const tray = (key: string) => aMaterialSlot({ slot_key: key, source: "bambu_ams", label: key });

describe("groupSlots", () => {
  it("orders positions by number inside each unit", () => {
    const { banks } = groupSlots([tray("ams:1:0"), tray("ams:0:10"), tray("ams:0:2")]);
    expect(banks.map(({ name, slots }) => [name, slots.map(({ label }) => label)])).toEqual([
      ["AMS B", ["B1"]],
      ["AMS A", ["A3", "A11"]],
    ]);
  });

  it.each([
    ["ams:0:0", "AMS A", "A1"],
    ["ams:3:3", "AMS D", "D4"],
    ["ams:128:0", "AMS HT-A", "HT-A"],
    ["ams:77:2", "AMS 77", "77-2"],
  ])("names %s as the printer does", (key, unit, name) => {
    const [bank] = groupSlots([tray(key)]).banks;
    expect([bank.name, bank.slots[0].label]).toEqual([unit, name]);
  });

  it.each([
    ["AMS lite-1", "AMS lite", "Slot 1"],
    ["AMS lite 2-4", "AMS lite 2", "Slot 4"],
    ["16-0", "AMS 16", "16-0"],
  ])("names the unit of tray %s and its place in it", (label, unit, name) => {
    const slot = aMaterialSlot({ slot_key: "ams:16:0", source: "bambu_ams", label });
    const [bank] = groupSlots([slot]).banks;
    expect([bank.name, bank.slots[0].label]).toEqual([unit, name]);
  });

  it("names a Flashforge station's slots by their number", () => {
    const slots = ["2", "1"].map((position) =>
      aMaterialSlot({
        slot_key: `flashforge_station:0:${position}`,
        source: "flashforge_station",
      }),
    );
    const [bank] = groupSlots(slots).banks;
    expect([bank.name, bank.slots.map(({ label }) => label)]).toEqual([
      "Material station",
      ["Slot 1", "Slot 2"],
    ]);
  });

  it("numbers the units of a Canvas from one", () => {
    const slot = aMaterialSlot({ slot_key: "elegoo_canvas:1:3", source: "elegoo_canvas" });
    const [bank] = groupSlots([slot]).banks;
    expect([bank.name, bank.slots[0].label]).toEqual(["Canvas 2", "Slot 3"]);
  });

  it.each([
    ["QIDI Box", "qidi_box"],
    ["CFS", "creality_cfs"],
  ] as const)("keeps the external spool beside a %s out of its bank", (_name, source) => {
    const box = aMaterialSlot({ slot_key: `${source}:1:1`, source });
    const outside = aMaterialSlot({ slot_key: `${source}:external`, source });
    const { banks, external } = groupSlots([outside, box]);
    expect([banks.map(({ slots }) => slots.length), external]).toEqual([[1], [outside]]);
  });

  it("keeps external inputs apart from feeds without a unit", () => {
    const external = tray("external");
    const manual = aMaterialSlot({ slot_key: "manual0", source: "manual", label: "Shelf" });
    expect(groupSlots([manual, external])).toEqual({
      banks: [],
      external: [external],
      other: [manual],
    });
  });
});

describe("loadedSlotName", () => {
  it.each([
    ["ams:0:3", "A4", "A4", "AMS A · A4"],
    ["ams:16:0", "AMS lite-1", "16-0", "AMS lite · Slot 1"],
    ["creality_cfs:2:3", "T2C", "Slot 3", "CFS 2 · Slot 3"],
    ["snapmaker_u1:0:2", "extruder1", "Toolhead 2", "Toolhead 2"],
    ["happy_hare:0:1", "gate 0", "Gate 1", "Multi-material unit · Gate 1"],
    ["elegoo_canvas:0:4", "3", "Slot 4", "Canvas 1 · Slot 4"],
    ["creality_cfs:external", "ext", "External spool", "External spool"],
    ["external", "vt_tray", "External spool", "External spool"],
    ["shelf-feed", "Left feed", "Left feed", "Left feed"],
    ["other:0:1", "Odd feed", "Odd feed", "Odd feed"],
  ])("names %s by its place and by its unit", (slot_key, label, place, full) => {
    expect(loadedSlotName({ slot_key, label })).toEqual({ place, full });
  });
});

describe("externalSpoolLabel", () => {
  it.each([
    ["the only input", "external", 1, "External spool"],
    ["the first of two inputs", "external", 2, "External spool 255"],
    ["the second of two inputs", "external:254", 2, "External spool 254"],
    ["a QIDI input", "qidi_box:external", 1, "External spool"],
  ])("names %s", (_case, slot_key, inputs, name) => {
    expect(externalSpoolLabel({ slot_key }, inputs)).toBe(name);
  });
});

describe("reportedSlots", () => {
  it("drops a Moonraker row without a spool number", () => {
    const active = aMaterialSlot({ source: "moonraker_spoolman", external_spool_id: 7 });
    const cleared = aMaterialSlot({ source: "moonraker_spoolman", external_spool_id: null });
    const box = aMaterialSlot({ source: "qidi_box" });
    expect(reportedSlots([active, cleared, box])).toEqual([active, box]);
  });
});
