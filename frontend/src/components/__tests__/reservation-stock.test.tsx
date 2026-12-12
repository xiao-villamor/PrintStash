/** Stock presentation preserves the difference between unavailable and zero grams. */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { formatReservationGrams, ReservationStockLine } from "@/components/reservation-stock";

describe("reservation stock", () => {
  it("keeps unavailable weights distinct from the explicit zero margin", () => {
    render(
      <ReservationStockLine
        stock={{
          spool_id: 9,
          name: null,
          filament_id: null,
          material: null,
          color_hex: null,
          location: null,
          observed_g: null,
          pending_g: "60",
          margin_g: "0",
          free_g: null,
        }}
      />,
    );
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
    expect(screen.getAllByText("0 g")).toHaveLength(1);
    expect(screen.getByText("60 g")).toBeVisible();
  });

  it("preserves server decimal precision in a localized unit", () => {
    expect(formatReservationGrams("1.234567890123456789", "de")).toBe("1,234567890123456789 g");
  });
});
