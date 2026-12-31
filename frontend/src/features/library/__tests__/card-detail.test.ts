/** A card states its measured size from the list row alone. */
import { describe, expect, it } from "vitest";
import { cardDimensions } from "../card-detail";

describe("cardDimensions", () => {
  it("shows the list row's three measured dimensions", () => {
    expect(cardDimensions({ x_mm: 210, y_mm: 110, z_mm: 40 })).toBe("210 × 110 × 40 mm");
  });
  it("rounds to one decimal", () => {
    expect(cardDimensions({ x_mm: 12.34, y_mm: 5, z_mm: 0.06 })).toBe("12.3 × 5 × 0.1 mm");
  });
  it("shows no size before a mesh is measured", () => {
    expect(cardDimensions(null)).toBeNull();
  });
});
