/** Each stack accounts for every print of its bucket, and its rate counts only decided prints. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { dayLabel } from "@/components/statistics/chart-format";
import { OutcomesChart } from "@/components/statistics/outcomes-chart";
import { givePlotsRoom } from "@/test-support/plots";
import { renderApp } from "@/test-support/render";

function show() {
  renderApp(
    <OutcomesChart
      rows={[
        { bucket: "2026-01-01", completed: 11, failed: 3, cancelled: 2 },
        { bucket: "2026-01-02", completed: 3, failed: 1, cancelled: 4 },
        { bucket: "2026-01-03", completed: 0, failed: 0, cancelled: 0 },
      ]}
      step="day"
      label="Print outcomes"
      height={240}
      formatBucket={dayLabel}
    />,
  );
  screen.getByRole("application", { name: "Print outcomes" }).focus();
}

describe("OutcomesChart", () => {
  beforeEach(givePlotsRoom);
  afterEach(() => vi.restoreAllMocks());

  it("prints the total of the busiest bucket", () => {
    show();
    expect(screen.getByText("16")).toBeVisible();
  });

  it("leaves cancelled prints out of the success rate", async () => {
    const user = userEvent.setup();
    show();
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(screen.getByText("Fri, Jan 2").parentElement).toHaveTextContent(
      "Completed3Failed1Cancelled4Success rate75%",
    );
  });

  it("gives an empty day no success rate", async () => {
    const user = userEvent.setup();
    show();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByText("Sat, Jan 3").parentElement).toHaveTextContent(
      /Completed0Failed0Cancelled0$/,
    );
  });
});
