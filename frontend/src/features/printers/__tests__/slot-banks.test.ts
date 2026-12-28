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
      ["AMS 1", ["Tray 0"]],
      ["AMS 0", ["Tray 2", "Tray 10"]],
    ]);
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
