/** A ranked list names every group in full and keeps unnamed groups quietly last. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RankingList } from "@/components/statistics/ranking-list";
import { namedFirst } from "@/lib/statistics-readings";
import { renderApp } from "@/test-support/render";

describe("namedFirst", () => {
  it("moves unnamed groups after named ones, keeping each side's order", () => {
    const rows = [
      { key: "a", unknown: true },
      { key: "b" },
      { key: "c", unknown: false },
      { key: "d", unknown: true },
    ];

    expect(namedFirst(rows).map((row) => row.key)).toEqual(["b", "c", "a", "d"]);
  });
});

describe("RankingList", () => {
  it("lays out each row: linked name, reading, note under the bar", () => {
    renderApp(
      <RankingList
        label="Queue wait"
        items={[
          {
            key: "1",
            label: "Voron",
            value: 600,
            shown: "10m",
            href: "/printers/1",
            note: "Slow waits: 30m",
          },
          { key: "2", label: "Ender", value: 300, shown: "5m" },
        ]}
      />,
    );

    const items = within(screen.getByRole("list", { name: "Queue wait" })).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["1Voron10mSlow waits: 30m", "2Ender5m"]);
    expect(screen.getByRole("link", { name: "Voron" })).toHaveAttribute("href", "/printers/1");
  });

  it("draws each name on a band as long as its share of the leader", () => {
    renderApp(
      <RankingList
        label="Materials"
        items={[
          { key: "pla", label: "PLA", value: 4, shown: "4 kg" },
          { key: "petg", label: "PETG", value: 1, shown: "1 kg" },
          { key: "none", label: "Material not recorded", value: 2, shown: "2 kg", unknown: true },
        ]}
      />,
    );

    const bands = within(screen.getByRole("list", { name: "Materials" }))
      .getAllByRole("listitem")
      .map((item) => item.querySelector<HTMLElement>("[aria-hidden]"));
    expect(bands.map((band) => band?.style.width)).toEqual(["100%", "25%", "50%"]);
    expect(bands[2]).toHaveClass("bg-muted");
    expect(bands[0]).toHaveClass("bg-chart-blue-band");
  });

  it("names rows without linking away in a preview", () => {
    renderApp(
      <RankingList
        label="Models"
        links={false}
        items={[{ key: "1", label: "Benchy", value: 3, shown: "3", href: "/models/1" }]}
      />,
    );

    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("Benchy")).toBeVisible();
  });
});
