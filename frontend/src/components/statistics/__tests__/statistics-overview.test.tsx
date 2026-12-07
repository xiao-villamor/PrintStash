/** The overview reads the catalog for the period and the one before it. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StatisticsOverview } from "@/components/statistics/statistics-overview";
import { overviewWindows } from "@/lib/statistics-overview";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const NOW = new Date(2026, 11, 6, 12);
const windows = overviewWindows("7d", NOW);
const today = windows?.current.days.at(-1) ?? "";
const before = windows?.previous.days.at(-1) ?? "";
const SERIES = "GET /api/v1/analytics/metrics/";

function row(bucket: string, values: Record<string, number>, keys = {}) {
  return {
    keys: { bucket, ...keys },
    n: 1,
    values: Object.fromEntries(
      Object.entries(values).map(([name, value]) => [name, { value, n: 1 }]),
    ),
  };
}

function series(url: string, current: unknown[], previous: unknown[]) {
  const from = new URL(url, "http://localhost").searchParams.get("from") ?? "";
  return json({ rows: from === windows?.current.from.toISOString() ? current : previous });
}

const ROUTES: RouteTable = {
  [`${SERIES}print_outcomes/series`]: (url) =>
    series(
      url,
      [row(today, { completed: 18, failed: 2, cancelled: 1 })],
      [row(before, { completed: 20, failed: 5, cancelled: 0 })],
    ),
  [`${SERIES}print_hours/series`]: (url) =>
    series(url, [row(today, { print_hours: 40 })], [row(before, { print_hours: 40 })]),
  [`${SERIES}print_filament_kg/series`]: (url) =>
    series(url, [row(today, { filament_kg: 0.25 })], [row(before, { filament_kg: 0.2 })]),
  [`${SERIES}print_cost/series`]: (url) =>
    series(url, [row(today, { total_cost: 9 })], [row(before, { total_cost: 10 })]),
  [`${SERIES}monthly_printer_totals/series`]: json({
    rows: [
      row(
        today,
        { completed: 15, failed: 0, cancelled: 0, total_cost: 7.5 },
        { printer_id: 1, printer_name: "Voron 2.4" },
      ),
      row(
        today,
        { completed: 3, failed: 2, cancelled: 1, total_cost: 1.5 },
        { printer_id: 3, printer_name: "Ender 3 V3" },
      ),
    ],
  }),
  [`${SERIES}failures_by_category`]: (url) => {
    const printer = new URL(url, "http://localhost").searchParams.get("printer_id");
    return json({
      rows:
        printer === "3" || printer === null
          ? [
              {
                keys: { failure_category: "adhesion" },
                n: 2,
                values: { failed: { value: 2, n: 2 } },
              },
            ]
          : [],
    });
  },
};

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("StatisticsOverview", () => {
  it("compares the period with the one before it", async () => {
    renderApp(<StatisticsOverview period="7d" currency="EUR" fallback={null} />, {
      routes: ROUTES,
    });

    const summary = await screen.findByRole("region", { name: "Period summary" });
    // 18 completed against 20; 90% success against 80%.
    expect(within(summary).getByText("18").nextSibling).toHaveTextContent("−10%");
    expect(within(summary).getByText("90%").nextSibling).toHaveTextContent("+10 pp");
    expect(within(summary).getByText("€9.00")).toBeVisible();
    expect(within(summary).getByText("€0.50")).toBeVisible();
  });

  it("colours a change by whether it is good news", async () => {
    renderApp(<StatisticsOverview period="7d" currency="EUR" fallback={null} />, {
      routes: ROUTES,
    });

    const summary = await screen.findByRole("region", { name: "Period summary" });
    expect(within(summary).getByText("+10 pp")).toHaveClass("text-success");
    // The same fall is bad news for prints and good news for cost.
    expect(within(summary).getByText("18").nextSibling).toHaveClass("text-destructive");
    expect(within(summary).getByText("€9.00").nextSibling).toHaveClass("text-success");
    expect(within(summary).getByText("+25%")).toHaveClass("text-muted-foreground");
  });

  it("lists each printer against the fleet rate", async () => {
    renderApp(<StatisticsOverview period="7d" currency="EUR" fallback={null} />, {
      routes: ROUTES,
    });

    const printers = await screen.findByRole("region", { name: "Printers" });
    const [, voron, ender] = within(printers).getAllByRole("row");
    expect(within(voron).getByRole("link", { name: "Voron 2.4" })).toHaveAttribute(
      "href",
      "/printers/1",
    );
    expect(ender).toHaveTextContent("60%");
    expect(
      within(printers).getByText("The mark on each bar is the fleet success rate, 90%."),
    ).toBeVisible();
  });

  it("splits failure causes by printer", async () => {
    renderApp(<StatisticsOverview period="7d" currency="EUR" fallback={null} />, {
      routes: ROUTES,
    });

    const causes = await screen.findByRole("region", { name: "Failure causes" });
    expect(within(causes).getByText("Adhesion")).toBeVisible();
    expect(await within(causes).findByTitle("Ender 3 V3: 2")).toBeInTheDocument();
  });

  it("keeps the legacy overview without the analytics projection", async () => {
    const onFallbackChange = vi.fn<(showing: boolean) => void>();
    renderApp(
      <StatisticsOverview
        period="7d"
        currency="EUR"
        fallback={<p>Legacy overview</p>}
        onFallbackChange={onFallbackChange}
      />,
      { routes: { [SERIES]: json({ status: "unavailable", reason: "disabled" }) } },
    );

    expect(await screen.findByText("Legacy overview")).toBeVisible();
    await waitFor(() => expect(onFallbackChange).toHaveBeenLastCalledWith(true));
  });

  it("keeps the legacy overview for all history", () => {
    renderApp(<StatisticsOverview period="all" currency="EUR" fallback={<p>Legacy overview</p>} />);

    expect(screen.getByText("Legacy overview")).toBeVisible();
  });

  it("offers a retry when the catalog cannot be read", async () => {
    const { route } = renderApp(<StatisticsOverview period="7d" currency="EUR" fallback={null} />, {
      routes: { ...ROUTES, [`${SERIES}print_hours/series`]: json({ detail: "boom" }, 500) },
    });
    await screen.findByText("Failed to load statistics.");
    route({ [`${SERIES}print_hours/series`]: ROUTES[`${SERIES}print_hours/series`] });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("region", { name: "Period summary" })).toBeVisible();
  });
});
