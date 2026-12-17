/**
 * The Library widget leads with the model count, follows with files and
 * collections, and draws how many models arrived each week with every week's
 * count in its label.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { LibraryGrowth } from "@/lib/api/home";
import { LibraryFiguresWidget } from "@/features/workshop-home/widgets/library";
import { adminSession, json, renderApp } from "@/test-support/render";

function weeks(...added: number[]): LibraryGrowth["weeks"] {
  return added.map((count, index) => ({
    starts_on: `2026-11-${String(2 + index * 7).padStart(2, "0")}`,
    added: count,
  }));
}

function show(growth: LibraryGrowth) {
  renderApp(<LibraryFiguresWidget />, {
    auth: adminSession({ verified: true }),
    routes: { "GET /api/v1/models/stats/growth?weeks=12": () => json(growth) },
  });
  return screen.findByRole("region", { name: "Library" });
}

describe("LibraryFiguresWidget", () => {
  it("counts what the library holds, with its recent growth", async () => {
    const widget = await show({
      model_count: 91,
      file_count: 98,
      collection_count: 18,
      weeks: weeks(0, 3, 0, 5),
    });

    const counts = await within(widget).findByRole("list");
    expect(
      within(counts)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["91Models", "98Files", "18Collections"]);
    expect(within(widget).getByText("+8 models in 12 weeks")).toBeVisible();
    expect(within(widget).getByRole("img")).toHaveAccessibleName(
      "week of Nov 2: 0, week of Nov 9: 3, week of Nov 16: 0, week of Nov 23: 5",
    );
    expect(within(widget).getByText("This week")).toBeVisible();
  });

  it("labels only the busiest week with the latest", async () => {
    const widget = await show({
      model_count: 9,
      file_count: 9,
      collection_count: 1,
      weeks: weeks(1, 6, 2),
    });

    const chart = await within(widget).findByRole("img");
    expect(chart.parentElement).toHaveTextContent(/^62Nov 2This week$/);
  });

  it("calls a quiet stretch what it is", async () => {
    const widget = await show({
      model_count: 4,
      file_count: 4,
      collection_count: 0,
      weeks: weeks(0, 0),
    });

    expect(await within(widget).findByText("No new models in 12 weeks")).toBeVisible();
  });
});
