/** A receipt can use either decimal separator regardless of the browser language. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { renderApp } from "@/test-support/render";
import { FilamentSpoolPrice } from "../filament-spool-price";

function receipt(price: string, weight: string) {
  const onApply = vi.fn<(cost: string) => void>();
  renderApp(<FilamentSpoolPrice currency="EUR" disabled={false} onApply={onApply} />, {
    locale: "es",
  });
  fireEvent.change(screen.getByLabelText("Precio de la bobina (EUR)"), {
    target: { value: price },
  });
  fireEvent.change(screen.getByLabelText("Peso neto de filamento (g)"), {
    target: { value: weight },
  });
  return { onApply, apply: screen.getByRole("button", { name: "Usar el coste calculado por kg" }) };
}

describe("FilamentSpoolPrice", () => {
  it.each([
    ["12,50", "500", "25"],
    ["12.50", "500", "25"],
    ["10", "800,5", "12,4922"],
    ["0", "500", "0"],
  ])("calculates the cost for %s per %s grams", (price, weight, expected) => {
    const { apply, onApply } = receipt(price, weight);
    fireEvent.click(apply);
    expect(onApply).toHaveBeenCalledExactlyOnceWith(expected);
  });

  it.each([
    ["", "500"],
    ["1,2.3", "500"],
    ["-1", "500"],
    ["1", "0"],
    ["1", "-2"],
    ["1", "1e999"],
  ])("rejects a receipt of %s for %s grams", (price, weight) => {
    expect(receipt(price, weight).apply).toBeDisabled();
  });
});
