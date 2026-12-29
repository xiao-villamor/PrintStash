/** The comparison says what was reported, and admits what was not. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FilamentNeeds, type FilamentNeedsRead } from "@/components/filament-needs";
import { aMaterialSlot } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { MaterialSlotRead } from "@/types";

const spool = (position: string, over: Partial<MaterialSlotRead> = {}) =>
  aMaterialSlot({ slot_key: `holder-${position}`, source: "manual", ...over });
const ready = (materialType: string | null): FilamentNeedsRead => ({
  status: "ready",
  scope: "file",
  needs: [{ toolIndex: 0, materialType, colorHex: null, weightG: null }],
});
async function show(read: FilamentNeedsRead, slots: MaterialSlotRead[]) {
  const app = renderApp(<FilamentNeeds read={read} printerId={4} />, {
    routes: {
      "GET /api/v1/printers/4/material-state": json({
        printer_id: 4,
        updated_at: "2026-01-01T04:30:00Z",
        provider_sync_enabled: true,
        tools: [],
        slots,
      }),
    },
  });
  const report = ["printers", 4, "material-state"];
  await waitFor(() => expect(app.client.getQueryState(report)?.status).toBe("success"));
}

describe("FilamentNeeds", () => {
  it("stays silent about a material the printer reports", async () => {
    await show(ready("PLA"), [spool("A", { material_type: "PLA" })]);
    expect(screen.getByRole("listitem")).toHaveTextContent(/^Filament 11PLA$/);
  });

  it("says once that a printer confirms no material", async () => {
    const need = { toolIndex: 0, materialType: "PETG", colorHex: null, weightG: null };
    const read: FilamentNeedsRead = {
      status: "ready",
      scope: "file",
      needs: [need, { ...need, toolIndex: 1, materialType: "PLA" }],
    };
    await show(read, [aMaterialSlot()]);
    expect(screen.getAllByText("Loaded material not confirmed.")).toHaveLength(1);
  });

  it("calls no filament missing when only a station names another material", async () => {
    await show(ready("PETG"), [aMaterialSlot({ source: "creality_cfs", material_type: "PLA" })]);
    expect(screen.getByRole("listitem")).toHaveTextContent(/^Filament 11PETG$/);
    expect(screen.getByText("Loaded material not confirmed.")).toBeVisible();
  });

  it("marks the one filament a tool cannot confirm", async () => {
    const slots = [
      spool("A", { material_type: "PLA", tool_key: "tool0" }),
      spool("B", { material_type: "PLA", tool_key: "tool1" }),
    ];
    const need = { materialType: "PLA", colorHex: null, weightG: null };
    const read: FilamentNeedsRead = {
      status: "ready",
      scope: "file",
      needs: [
        { ...need, toolIndex: 0 },
        { ...need, toolIndex: 2 },
      ],
    };
    await show(read, slots);
    expect(screen.getAllByRole("listitem").map((row) => row.textContent)).toEqual([
      "Filament 11PLA",
      "Filament 33PLANot confirmed",
    ]);
  });

  it("names a filament whose material the file leaves out", async () => {
    await show(ready(null), [spool("A", { material_type: "PLA" })]);
    expect(screen.getByRole("listitem")).toHaveTextContent(/^Filament 11Material unknown$/);
  });

  it("lists the filaments alone for a printer without slots", async () => {
    await show(ready("PLA"), []);
    expect(screen.getByRole("listitem")).toHaveTextContent(/^Filament 11PLA$/);
  });

  it("says when the file declares no filaments", async () => {
    const read: FilamentNeedsRead = { status: "ready", scope: "file", needs: [] };
    await show(read, [aMaterialSlot()]);
    expect(screen.getByText("This file doesn't say which filaments it needs.")).toBeVisible();
  });
});
