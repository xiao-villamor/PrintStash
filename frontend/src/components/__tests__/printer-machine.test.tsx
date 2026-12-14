/** The printer desk draws a reported QIDI Box as one bank of numbered slots. */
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
