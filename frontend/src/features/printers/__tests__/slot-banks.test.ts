/** Slots stand under the unit an operator finds them in, in the order it numbers them. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { groupSlots, reportedSlots } from "@/features/printers/slot-banks";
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
    ["AMS lite-1", "AMS lite", "AMS lite-1"],
    ["AMS lite 2-4", "AMS lite 2", "AMS lite 2-4"],
    ["16-0", "AMS 16", "16-0"],
  ])("names a unit without a letter as its tray %s does", (label, unit, name) => {
    const slot = aMaterialSlot({ slot_key: "ams:16:0", source: "bambu_ams", label });
    const [bank] = groupSlots([slot]).banks;
    expect([bank.name, bank.slots[0].label]).toEqual([unit, name]);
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

describe("reportedSlots", () => {
  it("drops a Moonraker row without a spool number", () => {
    const active = aMaterialSlot({ source: "moonraker_spoolman", external_spool_id: 7 });
    const cleared = aMaterialSlot({ source: "moonraker_spoolman", external_spool_id: null });
    const box = aMaterialSlot({ source: "qidi_box" });
    expect(reportedSlots([active, cleared, box])).toEqual([active, box]);
  });
});
