/** The printer desk draws each material station a printer reports as one bank of slots. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MachineMaterials } from "@/components/printer-machine";
import { renderApp } from "@/test-support/render";
import type { MaterialSlotRead } from "@/types";

function boxSlot(position: number, over: Partial<MaterialSlotRead> = {}): MaterialSlotRead {
  return {
    slot_key: `qidi_box:0:${position}`,
    label: `Box 1 slot ${position}`,
    tool_key: null,
    state: "loaded",
    presence_basis: "sensor",
    source: "qidi_box",
    confidence: "provider_reported",
    material_type: null,
    material_brand: null,
    color_hex: null,
    spool_id: null,
    spool_name: null,
    spool_filament_id: null,
    external_spool_id: null,
    observed_at: "2026-01-01T04:30:00",
    stale: false,
    ...over,
  };
}

function renderDesk(slots: MaterialSlotRead[], slotInUse?: string | null) {
  return renderApp(
    <MachineMaterials
      setup={{ slots, nozzle: undefined, isPending: false, isError: false }}
      reportsMaterials
      slotInUse={slotInUse}
    />,
  );
}

describe("MachineMaterials with a QIDI Box", () => {
  it("lists the slots in Box order with what each reports", () => {
    renderDesk([
      boxSlot(3, { state: "unknown" }),
      boxSlot(1, { external_spool_id: 7 }),
      boxSlot(4, { state: "empty" }),
      boxSlot(2),
    ]);

    const box = within(screen.getByRole("region", { name: "QIDI Box 1" }));
    const slots = box.getAllByRole("listitem");
    expect(slots.map((slot) => slot.textContent)).toEqual([
      "Slot 1LoadedFilaMan #7 (unverified)",
      "Slot 2Loaded",
      "Slot 3unknown",
      "Slot 4empty",
    ]);
  });

  it("drops FilaMan's number once the printer's report is stale", () => {
    renderDesk([boxSlot(1, { external_spool_id: 7, stale: true })]);

    const box = within(screen.getByRole("region", { name: "QIDI Box 1" }));
    expect(box.getByRole("listitem")).toHaveTextContent("Slot 1Loaded · Stale");
    expect(box.queryByText(/FilaMan/)).not.toBeInTheDocument();
  });
});

describe("MachineMaterials with a Creality CFS", () => {
  const cfsSlot = (unit: number, position: string, over: Partial<MaterialSlotRead> = {}) =>
    boxSlot(1, {
      slot_key: `creality_cfs:${unit}:${position}`,
      label: `CFS ${unit} slot ${position}`,
      source: "creality_cfs",
      ...over,
    });

  it("lists the slots by physical position with the reported material", () => {
    renderDesk([
      cfsSlot(1, "C", { state: "unknown" }),
      cfsSlot(1, "A", { material_type: "PLA", color_hex: "#9EA7AE" }),
      cfsSlot(1, "D"),
      cfsSlot(1, "B", { material_type: "PETG" }),
    ]);

    const unit = within(screen.getByRole("region", { name: "CFS 1" }));
    expect(unit.getAllByRole("listitem").map((slot) => slot.textContent)).toEqual([
      "Slot APLA",
      "Slot BPETG",
      "Slot Cunknown",
      "Slot DLoaded",
    ]);
    expect(unit.getByTitle("#9EA7AE")).toBeInTheDocument();
  });

  it("keeps each unit in its own bank", () => {
    renderDesk([cfsSlot(2, "A"), cfsSlot(1, "A"), cfsSlot(1, "B")]);

    const count = (name: string) =>
      within(screen.getByRole("region", { name })).getAllByRole("listitem").length;
    expect([count("CFS 1"), count("CFS 2")]).toEqual([2, 1]);
  });
});

describe("MachineMaterials with what a slot holds", () => {
  const slotText = (over: Partial<MaterialSlotRead>) => {
    renderDesk([boxSlot(1, { material_type: "PLA", material_brand: "Sample Maker", ...over })]);
    return screen.getByRole("listitem").textContent;
  };

  it("names the brand under the material", () => {
    expect(slotText({})).toBe("Slot 1PLASample Maker");
  });

  it("leaves out a brand the station reports as blank", () => {
    renderDesk([boxSlot(1, { material_type: "PLA", material_brand: "" })]);

    expect(screen.getByRole("listitem").querySelectorAll("span:empty")).toHaveLength(1);
  });

  it("says when no sensor saw the spool", () => {
    expect(slotText({ presence_basis: "declared" })).toBe("Slot 1PLASample MakerNo sensor reading");
  });

  it("keeps the last material beside an unknown state", () => {
    expect(slotText({ state: "unknown" })).toBe("Slot 1unknown · PLA");
  });

  it("names no material for an empty slot", () => {
    expect(slotText({ state: "empty" })).toBe("Slot 1empty");
  });
});

describe("MachineMaterials with a Happy Hare unit", () => {
  it("lists its gates in number order with their spool numbers", () => {
    const gate = (number: number) =>
      boxSlot(1, {
        slot_key: `happy_hare:0:${number}`,
        source: "happy_hare",
        presence_basis: "unknown",
        external_spool_id: 30 + number,
      });
    renderDesk([gate(10), gate(2), gate(0)]);

    const unit = within(screen.getByRole("region", { name: "Multi-material unit" }));
    expect(unit.getAllByRole("listitem").map((slot) => slot.textContent)).toEqual([
      "Gate 0LoadedSpoolman #30 (unverified)",
      "Gate 2LoadedSpoolman #32 (unverified)",
      "Gate 10LoadedSpoolman #40 (unverified)",
    ]);
  });
});

describe("MachineMaterials with a Snapmaker U1", () => {
  it("lists a slot for each toolhead", () => {
    renderDesk(
      [2, 1].map((number) =>
        boxSlot(number, { slot_key: `snapmaker_u1:0:${number}`, source: "snapmaker_u1" }),
      ),
    );

    const heads = within(screen.getByRole("region", { name: "Toolheads" }));
    expect(heads.getAllByRole("listitem").map((slot) => slot.textContent)).toEqual([
      "Toolhead 1Loaded",
      "Toolhead 2Loaded",
    ]);
  });
});

describe("MachineMaterials with written lanes", () => {
  it("shows what was written beside an unknown state", () => {
    renderDesk([
      boxSlot(1, {
        slot_key: "moonraker_lanes:0:1",
        source: "moonraker_lanes",
        state: "unknown",
        presence_basis: "unknown",
        material_type: "PETG",
        external_spool_id: 32,
      }),
    ]);

    const lanes = within(screen.getByRole("region", { name: "Filament lanes" }));
    expect(lanes.getByRole("listitem")).toHaveTextContent(
      "Lane 1unknown · PETGSpoolman #32 (unverified)",
    );
  });
});

describe("MachineMaterials with a Flashforge station", () => {
  const stationSlot = (position: number, over: Partial<MaterialSlotRead> = {}) =>
    boxSlot(position, {
      slot_key: `flashforge_station:0:${position}`,
      source: "flashforge_station",
      presence_basis: "unknown",
      material_type: "PLA",
      ...over,
    });
  const slotTexts = () =>
    within(screen.getByRole("region", { name: "Material station" }))
      .getAllByRole("listitem")
      .map((slot) => slot.textContent);

  it("lists each slot with what the printer says of it", () => {
    renderDesk([
      stationSlot(1),
      stationSlot(2, { state: "empty", material_type: null }),
      stationSlot(3, { state: "unknown", material_type: null }),
      stationSlot(4, { material_type: null }),
    ]);

    expect(slotTexts()).toEqual(["Slot 1PLA", "Slot 2empty", "Slot 3unknown", "Slot 4Loaded"]);
  });

  it("marks only the slot in use", () => {
    renderDesk([stationSlot(1), stationSlot(2)], "flashforge_station:0:2");

    expect(slotTexts()).toEqual(["Slot 1PLA", "Slot 2 · In usePLA"]);
  });

  it("marks no slot when the printer names none", () => {
    renderDesk([stationSlot(1), stationSlot(2)], null);

    expect(slotTexts()).toEqual(["Slot 1PLA", "Slot 2PLA"]);
  });

  it("marks no stale slot as in use", () => {
    renderDesk([stationSlot(1, { stale: true })], "flashforge_station:0:1");

    expect(slotTexts()).toEqual(["Slot 1PLA · Stale"]);
  });
});
