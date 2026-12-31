/** Columns compare finished buckets with their average and name the ones worth reading first. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BarsChart } from "@/components/statistics/bars-chart";
import { dayLabel } from "@/components/statistics/chart-format";
import { givePlotsRoom } from "@/test-support/plots";
import { renderApp } from "@/test-support/render";

function show(values: (number | null)[]) {
  renderApp(
    <BarsChart
      data={values.map((current, index) => ({ day: `2026-01-0${index + 1}`, current }))}
      label="Prints"
      height={240}
      step="day"
      formatValue={(value) => `${value} prints`}
      formatBucket={dayLabel}
    />,
  );
}

describe("BarsChart", () => {
  beforeEach(givePlotsRoom);
  afterEach(() => vi.restoreAllMocks());

  it("names the average of three finished buckets", () => {
    show([3, 7, 5]);
    expect(screen.getByText("Average 5 prints")).toBeVisible();
  });

  it("leaves the average out for two buckets", () => {
    show([3, 7]);
    expect(screen.queryByText(/Average/)).toBeNull();
  });

  it("prints the peak beside the latest reading", () => {
    show([3, 7, 5]);
    expect(screen.getByText("7 prints")).toBeVisible();
    expect(screen.getByText("5 prints")).toBeVisible();
  });

  it("reads an unmeasured bucket as missing", async () => {
    const user = userEvent.setup();
    show([2, null]);
    screen.getByRole("application", { name: "Prints" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByText("Fri, Jan 2").parentElement).toHaveTextContent("Prints—");
  });
});
