/** What a printer holds is on screen while a print is prepared, and stays current. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FilamentNeeds, type FilamentNeedsRead } from "@/components/filament-needs";
import { PrinterRecordedSlots } from "@/components/printer-recorded-slots";
import { aMaterialSlot } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { MaterialSlotRead } from "@/types";

const STATE = "GET /api/v1/printers/4/material-state";
const holding = (slots: MaterialSlotRead[]) =>
  json({
    printer_id: 4,
    updated_at: "2026-01-01T04:30:00Z",
    provider_sync_enabled: true,
    tools: [],
    slots,
  });
const pla = aMaterialSlot({ material_type: "PLA", color_hex: "#000000" });
const byHand = { ...pla, source: "manual" } satisfies MaterialSlotRead;
function Beside({ material }: { material: string }) {
  const read: FilamentNeedsRead = {
    status: "ready",
    scope: "file",
    needs: [{ toolIndex: 0, materialType: material, colorHex: null, weightG: null }],
  };
  return (
    <>
      <FilamentNeeds read={read} printerId={4} />
      <PrinterRecordedSlots printerId={4} />
    </>
  );
}

describe("PrinterRecordedSlots", () => {
  afterEach(() => vi.useRealTimers());

  it("shows units before feeds without one", async () => {
    renderApp(<PrinterRecordedSlots printerId={4} />, {
      routes: {
        [STATE]: holding([
          aMaterialSlot({ slot_key: "manual0", label: "Shelf", source: "manual" }),
          aMaterialSlot({ slot_key: "external", label: "External spool", source: "bambu_ams" }),
          pla,
        ]),
      },
    });

    const recorded = within(await screen.findByRole("region", { name: "Recorded printer slots" }));
    expect(recorded.getAllByRole("listitem").map((slot) => slot.textContent)).toEqual([
      "BlackASlot APLA",
      "External spoolLoaded",
      "ShelfLoaded",
    ]);
  });

  it("shows an out-of-date slot as unknown", async () => {
    renderApp(<PrinterRecordedSlots printerId={4} />, {
      routes: { [STATE]: holding([{ ...pla, stale: true }]) },
    });
    const slot = await screen.findByRole("listitem");
    expect(slot).toHaveTextContent(/^ASlot Aunknown$/);
    expect(slot).toHaveAttribute("title", "stale · treated as unknown");
  });

  it("shows a spool loaded while it is open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const app = renderApp(<Beside material="PETG" />, {
      routes: { [STATE]: holding([byHand]) },
    });
    expect(await screen.findByText("Not found")).toBeVisible();

    app.route({ [STATE]: holding([{ ...byHand, material_type: "PETG" }]) });
    await act(() => vi.advanceTimersByTimeAsync(2_100));

    await waitFor(() => expect(screen.queryByText("Not found")).not.toBeInTheDocument());
    expect(screen.getByRole("region", { name: "Recorded printer slots" })).toHaveTextContent(
      "PETG",
    );
  });

  it("recovers from a failed read on retry", async () => {
    const app = renderApp(<Beside material="PETG" />, {
      routes: { [STATE]: json({ detail: "unavailable" }, 503) },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load printer materials");
    expect(screen.getByText("PETG")).toBeVisible();
    expect(screen.queryByText(/Not found|not confirmed/i)).not.toBeInTheDocument();

    app.route({ [STATE]: holding([byHand]) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Not found")).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});
