/** A day still in progress joins the line dashed instead of reading as a fall. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { drawn } from "@/components/statistics/chart-format";
import { TrendChart } from "@/components/statistics/trend-chart";
import { givePlotsRoom } from "@/test-support/plots";
import { renderApp } from "@/test-support/render";

const NOW = new Date(2026, 11, 15, 12);
const points = [
  { day: "2026-12-13", current: 8 },
  { day: "2026-12-14", current: 9 },
  { day: "2026-12-15", current: 2 },
];

describe("drawn", () => {
  it("bridges the settled line to today with a dashed segment", () => {
    expect(
      drawn(points, "day", NOW).map(({ settled, running, partial }) => [settled, running, partial]),
    ).toEqual([
      [8, null, false],
      [9, 9, false],
      [null, 2, true],
    ]);
  });

  it("draws a window that ended before today as settled", () => {
    const earlier = new Date(2026, 11, 20);
    expect(
      drawn(points, "day", earlier).every((point) => point.running === null && !point.partial),
    ).toBe(true);
  });

  it("reads a running month the same way", () => {
    const months = [
      { day: "2026-11-01", current: 40 },
      { day: "2026-12-01", current: 12 },
    ];
    expect(drawn(months, "month", NOW).at(-1)).toMatchObject({ settled: null, partial: true });
  });
});

describe("TrendChart", () => {
  const week = [3, 7, null, 4].map((current, index) => ({ day: `2026-12-0${index + 1}`, current }));
  const show = (domain?: [number, number]) =>
    renderApp(
      <TrendChart
        points={week}
        label="Prints"
        comparing={false}
        seriesLabel="Prints"
        formatValue={(value) => `${value} prints`}
        domain={domain}
        now={NOW}
      />,
    );

  beforeEach(givePlotsRoom);
  afterEach(() => vi.restoreAllMocks());

  it("names the highest reading", () => {
    show();
    expect(screen.getByText("7 prints")).toBeVisible();
  });

  it("names the lowest reading of a rate", () => {
    show([0, 100]);
    expect(screen.getByText("3 prints")).toBeVisible();
  });

  it("reads the latest day first from the keyboard", async () => {
    const user = userEvent.setup();
    show();
    screen.getByRole("application", { name: "Prints" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByText("Fri, Dec 4").parentElement).toHaveTextContent("Prints4 prints");
  });

  it("reads a day without a value as missing", async () => {
    const user = userEvent.setup();
    show();
    screen.getByRole("application", { name: "Prints" }).focus();
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(screen.getByText("Thu, Dec 3").parentElement).toHaveTextContent("Prints—");
  });

  it("closes the reading on Escape", async () => {
    const user = userEvent.setup();
    show();
    screen.getByRole("application", { name: "Prints" }).focus();
    await user.keyboard("{ArrowLeft}{Escape}");
    expect(screen.queryByText("Fri, Dec 4")).toBeNull();
  });
});
