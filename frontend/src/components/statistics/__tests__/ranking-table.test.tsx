/** A ranking reads as an ordered table against its leader, whatever order the rows arrive in. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RankingTable, type RankingRow } from "@/components/statistics/ranking-table";
import { renderApp } from "@/test-support/render";

function row(name: string, measure: number): RankingRow {
  return { key: name, name, measure, cells: [`${measure * 10} g`] };
}

function renderRanking(rows: RankingRow[]) {
  return renderApp(
    <RankingTable
      title="Most printed models"
      nameLabel="Model"
      measureLabel="Prints"
      formatMeasure={String}
      columns={["Filament"]}
      rows={rows}
    />,
  );
}

function rankedNames() {
  return within(screen.getByRole("table"))
    .getAllByRole("rowheader")
    .map((header) => header.textContent);
}

describe("RankingTable", () => {
  it("orders the rows by their ranked figure", () => {
    renderRanking([row("Cube", 3), row("Benchy", 9), row("Clip", 5)]);

    expect(rankedNames()).toEqual(["Benchy", "Clip", "Cube"]);
    const leader = screen.getByRole("row", { name: /Benchy/ });
    expect(leader).toHaveTextContent("53%");
    expect(leader).toHaveTextContent("90 g");
  });

  it("names how many rows the top eight leave out", () => {
    renderRanking(Array.from({ length: 10 }, (_, index) => row(`Model ${index + 1}`, index + 1)));

    expect(screen.getByText("Top 8 of 10 by Prints")).toBeVisible();
    expect(rankedNames()).toHaveLength(8);
    expect(rankedNames()[0]).toBe("Model 10");
  });

  it("leaves out rows with nothing to rank", () => {
    renderRanking([row("Cube", 0), row("Benchy", 2)]);

    expect(rankedNames()).toEqual(["Benchy"]);
    expect(screen.getByText("By Prints")).toBeVisible();
  });

  it("says when the period has nothing to rank", () => {
    renderRanking([row("Cube", 0)]);

    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByText("No data for this period")).toBeVisible();
  });
});
