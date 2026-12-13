/** A composer forecast is usable only while the server's observation is current. */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ComposerReservationPreview } from "@/components/composer-reservation-preview";
import type { useReservationPreview } from "@/features/printers/spool-reservations";
import type { ReservationPreview } from "@/types/spool-reservations";

const data: ReservationPreview = {
  file_id: 17,
  plate_index: 2,
  printer_id: 7,
  quantity: 1,
  first_short_copy: null,
  reason: "demand_unverified",
  state: "needs_review",
  observation: { state: "fresh", observed_at: "2020-01-01T10:00:00Z", fresh_until: null },
  rolls: [
    {
      stock: {
        spool_id: 6,
        filament_id: 8,
        name: "PLA",
        material: "PLA",
        color_hex: null,
        location: null,
        observed_g: "100",
        pending_g: "0",
        margin_g: "0",
        free_g: null,
      },
      tool_indexes: [],
      demand_g: null,
      shortage_g: null,
      replacements: [],
    },
  ],
};

function renderForecast(data: ReservationPreview) {
  const refetch = vi.fn<ReturnType<typeof useReservationPreview>["refetch"]>();
  render(
    <ComposerReservationPreview
      query={{ data, refetch, isError: false, isFetching: false, error: null }}
      printer={() => "Workshop"}
      group={null}
    />,
  );
  return refetch;
}

describe("composer reservation review", () => {
  it.each([
    { printerId: 7, text: "Load the replacement on Workshop · AMS 1 · Tray 2" },
    { printerId: null, text: "Load the replacement once a printer is assigned." },
  ])(
    "guides the loading change with no recommendation (printer $printerId)",
    ({ printerId, text }) => {
      const roll = data.rolls[0]!;
      const loading = { printer_id: printerId, slot_key: "ams:0:1", tool_indexes: [0] };
      renderForecast({
        ...data,
        printer_id: printerId,
        reason: "insufficient_stock",
        state: "shortage",
        rolls: [{ ...roll, shortage_g: "20", loading }],
      });

      expect(screen.getByText(text)).toBeVisible();
    },
  );

  it("shows free grams for a recommended spool", () => {
    const roll = data.rolls[0]!;
    renderForecast({
      ...data,
      reason: "insufficient_stock",
      state: "shortage",
      rolls: [
        {
          ...roll,
          shortage_g: "20",
          replacements: [
            {
              spool_id: 9,
              spool_filament_id: 8,
              spool_selection_target: "target",
              name: "Backup",
              material: "PLA",
              color_hex: null,
              location: "B04",
              free_g: "80",
              loading: { printer_id: 7, slot_key: null, tool_indexes: [] },
            },
          ],
        },
      ],
    });
    expect(screen.getByText(/Free 80 g/)).toBeVisible();
  });

  it("explains an unknown plate demand without inventing a quantity", () => {
    renderForecast(data);
    expect(
      screen.getByText(/Plate 2.*Workshop.*Filament demand could not be verified/),
    ).toBeVisible();
    expect(screen.queryByText("Needs 0 g")).not.toBeInTheDocument();
  });

  it("offers a fresh check for an expired observation", async () => {
    const refetch = renderForecast({
      ...data,
      observation: { ...data.observation, fresh_until: "2020-01-01T10:05:00Z" },
    });
    expect(screen.getByText("Stock check expired.")).toBeVisible();
    expect(screen.queryByText("100 g")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(refetch).toHaveBeenCalledOnce();
  });
});
