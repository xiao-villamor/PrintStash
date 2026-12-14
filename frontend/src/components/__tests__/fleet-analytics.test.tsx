/**
 * Fleet analytics fits the page and explains the period: headline use, each
 * printer's states on a time axis, and a heatmap of hourly or daily use.
 */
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

/** Two hours: Voron prints one and idles one; Mk4 is offline throughout. */
function twoPrinters(): FleetHistory {
  const at = (hour: number) => new Date(START + hour * 3_600_000).toISOString();
  return {
    starts_at: at(0),
    ends_at: at(2),
    t: [at(0), at(1)],
    rows: [
      {
        printer_id: 4,
        name: "Voron",
        utilization: [
          { printing_seconds: 3600, available_seconds: 3600, rate: 1 },
          { printing_seconds: 0, available_seconds: 3600, rate: 0 },
        ],
        state: [
          { printer_id: 4, starts_at: at(0), ends_at: at(1), state: "printing" },
          { printer_id: 4, starts_at: at(1), ends_at: at(2), state: "idle" },
        ],
      },
      {
        printer_id: 5,
        name: "Mk4",
        utilization: [
          { printing_seconds: 0, available_seconds: 3600, rate: 0 },
          { printing_seconds: 0, available_seconds: 3600, rate: 0 },
        ],
        state: [{ printer_id: 5, starts_at: at(0), ends_at: at(2), state: "offline" }],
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
    const headers = within(table).getAllByRole("columnheader").slice(1, -1);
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

  it("names each state colour in the activity", async () => {
    renderAnalytics({ [HISTORY]: json(history(24, 1)) });

    const panel = await screen.findByRole("region", { name: "Printer activity" });
    const legend = (text: string) =>
      within(panel)
        .getAllByText(text)
        .filter((label) => !label.classList.contains("sr-only"));
    expect(legend("printing")).toHaveLength(1);
    expect(legend("No data")).toHaveLength(1);
  });

  it("sums the period across the fleet", async () => {
    renderAnalytics({ [HISTORY]: json(twoPrinters()) });

    const summary = await screen.findByRole("region", { name: "Period summary" });
    expect(within(summary).getByText("Fleet utilization").previousSibling).toHaveTextContent("25%");
    expect(within(summary).getByText("Time printing").previousSibling).toHaveTextContent("1 hr");
    expect(within(summary).getByText("Busiest: Voron").previousSibling).toHaveTextContent("50%");
    expect(within(summary).getByText("Time offline").previousSibling).toHaveTextContent("50%");
  });

  it("describes each printer's time beside its timeline", async () => {
    renderAnalytics({ [HISTORY]: json(twoPrinters()) });

    const panel = await screen.findByRole("region", { name: "Printer activity" });
    expect(within(panel).getByText("50% printing · 1 hr")).toBeVisible();
    expect(within(panel).getByText("offline 2 hr")).toBeVisible();
    expect(
      within(panel).getByRole("img", { name: "Voron: printing 1 hr, idle 1 hr" }),
    ).toBeVisible();
    expect(within(panel).getByTitle(/^printing · .+–.+ · 1 hr$/)).toBeInTheDocument();
  });

  it("ends each heatmap row, the fleet row included, with its period total", async () => {
    renderAnalytics({ [HISTORY]: json(twoPrinters()) });

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    const voron = within(table).getByRole("row", { name: /^Voron/ });
    expect(within(voron).getAllByRole("cell").at(-1)).toHaveTextContent("50%");
    const fleet = within(table).getByRole("row", { name: /^All printers/ });
    expect(within(fleet).getAllByRole("cell").at(-1)).toHaveTextContent("25%");
  });

  it("keeps a sliver of use visible instead of rounding it to zero", async () => {
    const data = history(24, 1);
    data.rows[0]!.utilization[0] = {
      printing_seconds: 60,
      available_seconds: 86_400,
      rate: 0.0007,
    };
    renderAnalytics({ [HISTORY]: json(data) });

    const table = await screen.findByRole("table", { name: "Printer utilization" });
    expect(within(table).getAllByText("<1%").length).toBeGreaterThan(0);
  });

  it("says when the history is unavailable", async () => {
    renderAnalytics({ [HISTORY]: json({ status: "unavailable", reason: "disabled" }) });

    expect(await screen.findByText("Analytics series are unavailable.")).toBeVisible();
  });
});
