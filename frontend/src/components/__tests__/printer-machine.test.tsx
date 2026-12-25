/** The printer desk draws each reported QIDI Box or CFS unit as one bank of slots. */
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

function renderDesk(slots: MaterialSlotRead[]) {
  return renderApp(
    <MachineMaterials
      setup={{ slots, nozzle: undefined, isPending: false, isError: false }}
      reportsMaterials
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
