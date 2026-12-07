/** Fleet analytics fits the page: a heatmap of hourly or daily use, and each printer's states. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { FleetAnalytics } from "@/components/fleet-analytics";
import type { FleetHistory } from "@/lib/api/analytics";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const HISTORY = "GET /api/v1/analytics/fleet/history";
const START = Date.parse("2026-03-01T00:00:00Z");

function history(columns: number, hours: number): FleetHistory {
  const at = (index: number) => new Date(START + index * hours * 3_600_000).toISOString();
  const cell = (rate: number | null) => ({
    printing_seconds: (rate ?? 0) * 3600,
    available_seconds: 3600,
    rate,
  });
  return {
    starts_at: at(0),
    ends_at: at(columns),
    t: Array.from({ length: columns }, (_, index) => at(index)),
    rows: [
      {
        printer_id: 4,
        name: "Voron",
        utilization: Array.from({ length: columns }, (_, index) => cell(index === 0 ? 0.5 : null)),
        state: [{ printer_id: 4, starts_at: at(0), ends_at: at(columns), state: "printing" }],
      },
    ],
  };
}

function renderAnalytics(routes: RouteTable) {
  return renderApp(<FleetAnalytics />, { routes });
}

describe("FleetAnalytics", () => {
  it("keeps a day of hours inside the page width", async () => {
    renderAnalytics({ [HISTORY]: json(history(24, 1)) });

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    expect(table).toHaveClass("table-fixed", "w-full");
  });

  it("leaves an hour's rate to its colour and screen readers", async () => {
    renderAnalytics({ [HISTORY]: json(history(24, 1)) });

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    expect(within(table).getByText("50%")).toHaveClass("sr-only");
  });

  it("labels only every few hours in the header", async () => {
    renderAnalytics({ [HISTORY]: json(history(24, 1)) });

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    const headers = within(table).getAllByRole("columnheader").slice(1);
    expect(headers.filter((header) => !header.querySelector(".sr-only"))).toHaveLength(8);
  });

  it("prints each day's rate in its cell", async () => {
    const user = userEvent.setup();
    renderAnalytics({
      [HISTORY]: (url: string) => json(url.includes("period=7d") ? history(7, 24) : history(24, 1)),
    });

    await user.click(await screen.findByRole("tab", { name: "7 days" }));

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    expect(await within(table).findByText("50%")).not.toHaveClass("sr-only");
  });

  it("names each state colour in the history", async () => {
    renderAnalytics({ [HISTORY]: json(history(24, 1)) });

    const panel = await screen.findByRole("region", { name: "State history" });
    const legend = (text: string) =>
      within(panel)
        .getAllByText(text)
        .filter((label) => !label.classList.contains("sr-only"));
    expect(legend("printing")).toHaveLength(1);
    expect(legend("No data")).toHaveLength(1);
  });

  it("says when the history is unavailable", async () => {
    renderAnalytics({ [HISTORY]: json({ status: "unavailable", reason: "disabled" }) });

    expect(await screen.findByText("Analytics series are unavailable.")).toBeVisible();
  });
});
