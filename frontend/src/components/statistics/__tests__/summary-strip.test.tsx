/** A summary strip asks for the layout its box needs: filled in a panel, packed in a preview. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { renderApp } from "@/test-support/render";

const items: SummaryItem[] = ["Models", "Files", "Collections", "Added"].map((label) => ({
  label,
  value: "1",
  change: null,
  better: "neither",
}));

function cells() {
  return screen.getAllByText(/^(Models|Files|Collections|Added)$/).map((label) => {
    // The label sits in the cell; the cell carries the strip's inset.
    const cell = label.parentElement;
    if (!cell) throw new Error(`${label.textContent} has no cell`);
    return cell;
  });
}

// jsdom lays nothing out, so these read the layout the strip asks the browser for.
describe("SummaryStrip", () => {
  it("shares a filled box's height between its rows", () => {
    renderApp(<SummaryStrip items={items} framed={false} columns={2} fill />);
    const strip = screen.getByRole("region", { name: "Period summary" });
    expect(strip).toHaveClass("h-full", "auto-rows-[minmax(min-content,1fr)]");
    expect(strip.parentElement).toHaveClass("h-full");
  });

  it("keeps a filled strip's cells on the panel's inset", () => {
    renderApp(<SummaryStrip items={items} framed={false} columns={2} fill />);
    for (const cell of cells()) {
      expect(cell).toHaveClass("p-4");
      expect(cell).not.toHaveClass("px-3");
    }
  });

  it("packs a fixed preview's cells tighter", () => {
    renderApp(<SummaryStrip items={items} framed={false} columns={2} />);
    expect(screen.getByRole("region", { name: "Period summary" })).not.toHaveClass("h-full");
    for (const cell of cells()) expect(cell).toHaveClass("px-3", "py-3");
  });
});
