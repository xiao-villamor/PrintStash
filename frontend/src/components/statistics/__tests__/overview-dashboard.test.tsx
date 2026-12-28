/** The overview is the user's own dashboard, read from the catalog for the period and the one before it. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OverviewDashboard } from "@/components/statistics/overview-dashboard";
import type { DashboardPanel } from "@/lib/api/dashboards";
import { overviewWindows } from "@/lib/statistics-overview";
import { reading } from "@/test-support/readings";
import { watchDownloads } from "@/test-support/downloads";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const NOW = new Date(2026, 11, 6, 12);
const windows = overviewWindows({ kind: "preset", preset: "7d" }, NOW);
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

function costRow(bucket: string, value: number | null, known: number, completed: number) {
  return {
    keys: { bucket },
    n: completed,
    values: { total_cost: { value, n: known } },
  };
}

function series(url: string, current: unknown[], previous: unknown[]) {
  const from = new URL(url, "http://localhost").searchParams.get("from") ?? "";
  return json({ rows: from === windows?.current.from.toISOString() ? current : previous });
}

const UNSCOPED = { collection_id: null, material_type: null };
const DEFAULT: DashboardPanel[] = [
  { id: "summary", kind: "summary", printer_id: null, width: 3, ...UNSCOPED },
  {
    id: "completed",
    kind: "trend",
    measure: "completed_prints",
    step: "day",
    chart: "line",
    printer_id: null,
    width: 2,
    ...UNSCOPED,
  },
  {
    id: "causes",
    kind: "failure_causes",
    sort_by: "value",
    direction: "desc",
    printer_id: null,
    width: 1,
    ...UNSCOPED,
  },
  { id: "printers", kind: "printers", width: 3, ...UNSCOPED },
];
const LAYOUT = "/api/v1/analytics/dashboards/overview";

const ROUTES: RouteTable = {
  [`GET ${LAYOUT}`]: json({ panels: DEFAULT, customized: false }),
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
    series(url, [costRow(today, 9, 18, 18)], [costRow(before, 10, 20, 20)]),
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
  [`${SERIES}failures_by_printer`]: json({
    rows: [
      {
        keys: { printer_id: 3, failure_category: "adhesion" },
        n: 2,
        values: { failed: { value: 2, n: 2 } },
      },
      {
        keys: { printer_id: 1, failure_category: "clog" },
        n: 1,
        values: { failed: { value: 1, n: 1 } },
      },
    ],
    labels: { printers: { "1": "Voron 2.4", "3": "Ender 3 V3" }, models: {}, collections: {} },
  }),
};

function renderOverview(routes: RouteTable = ROUTES, period: "7d" | "all" = "7d") {
  return renderApp(
    <OverviewDashboard
      range={{ kind: "preset", preset: period }}
      currency="EUR"
      fallback={<p>Legacy overview</p>}
    />,
    { routes },
  );
}

/** The summary strip inside the summary panel; both carry the summary's name. */
async function summaryStrip() {
  return waitFor(() => {
    const [, strip] = screen.getAllByRole("region", { name: "Period summary" });
    if (!strip) throw new Error("The summary strip has not loaded");
    return strip;
  });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
});

/** The change chip on its own line under a figure's reading. */
function changeOf(summary: HTMLElement, shown: string) {
  const line = within(summary).getByText(reading(shown)).closest("div")?.nextElementSibling;
  return line?.firstElementChild ?? null;
}

describe("OverviewDashboard", () => {
  it("downloads its panels as a file", async () => {
    const saved = watchDownloads();
    const file = { format: "printstash.statistics-dashboard", version: 1, name: "Overview" };
    renderOverview({
      ...ROUTES,
      "GET /api/v1/analytics/dashboards/overview/export": json(file),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Export" }));

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]?.name).toBe("Overview.json");
    expect(JSON.parse(await saved[0]!.blob.text())).toEqual(file);
  });

  it("compares the period with the one before it", async () => {
    renderOverview();

    const summary = await summaryStrip();
    // 18 completed against 20; 90% success against 80%.
    expect(changeOf(summary, "18")).toHaveTextContent("−10%");
    expect(changeOf(summary, "90%")).toHaveTextContent("+10 pp");
    expect(within(summary).getByText(reading("9.00 EUR"))).toBeVisible();
    expect(within(summary).getByText(reading("0.50 EUR"))).toBeVisible();
  });

  it("compares averages weighted by prints with known cost in each period", async () => {
    renderOverview({
      ...ROUTES,
      [`${SERIES}print_cost/series`]: (url) =>
        series(
          url,
          [costRow("2026-11-01", 0, 1, 8), costRow("2026-12-01", 6, 2, 10)],
          [costRow(before, 10, 10, 20)],
        ),
    });

    const summary = await summaryStrip();
    expect(changeOf(summary, "2.00 EUR")).toHaveTextContent("+100%");
  });

  it("leaves the average unknown when no print has a cost", async () => {
    renderOverview({
      ...ROUTES,
      [`${SERIES}print_cost/series`]: json({ rows: [costRow(today, null, 0, 18)] }),
    });

    const summary = await summaryStrip();
    expect(within(summary).getAllByText("—")).toHaveLength(2);
  });

  it("uses each printer's cost coverage for its average", async () => {
    renderOverview();

    const printers = await screen.findByRole("region", { name: "Printers against the fleet" });
    expect(await within(printers).findByRole("row", { name: /^Voron 2\.4/ })).toHaveTextContent(
      "7.50 EUR",
    );
    expect(within(printers).getByRole("row", { name: /^Ender 3 V3/ })).toHaveTextContent(
      "1.50 EUR",
    );
  });

  it("distinguishes a recorded zero from a missing cost in the printer panel", async () => {
    const panel: DashboardPanel = {
      ...UNSCOPED,
      id: "cost",
      kind: "by_printer",
      measure: "print_cost",
      sort_by: "value",
      direction: "desc",
      width: 1,
    };
    renderOverview({
      ...ROUTES,
      [`GET ${LAYOUT}`]: json({ panels: [panel], customized: true }),
      [`${SERIES}monthly_printer_totals/series`]: json({
        rows: [costRow(today, null, 0, 1), costRow(today, 0, 1, 1)].map((entry, i) => ({
          ...entry,
          keys: { ...entry.keys, printer_id: i + 1, printer_name: i ? "Ender" : "Voron" },
        })),
      }),
    });

    const list = await screen.findByRole("list", { name: "Filament cost by printer" });
    const [free, unknown] = within(list).getAllByRole("listitem");
    expect(free).toHaveTextContent("Ender€0.00");
    expect(unknown).toHaveTextContent("Voron—");
  });

  it("colours a change by whether it is good news", async () => {
    renderOverview();

    const summary = await summaryStrip();
    expect(within(summary).getByText("+10 pp")).toHaveClass("text-success");
    // The same fall is bad news for prints and good news for cost.
    expect(changeOf(summary, "18")).toHaveClass("text-destructive");
    expect(changeOf(summary, "9.00 EUR")).toHaveClass("text-success");
    expect(within(summary).getByText("+25%")).toHaveClass("text-muted-foreground");
  });

  it("lists each printer against the fleet rate", async () => {
    renderOverview();

    const printers = await screen.findByRole("region", { name: "Printers against the fleet" });
    const voron = await within(printers).findByRole("row", { name: /^Voron 2\.4/ });
    const ender = within(printers).getByRole("row", { name: /^Ender 3 V3/ });
    expect(within(voron).getByRole("link", { name: "Voron 2.4" })).toHaveAttribute(
      "href",
      "/printers/1",
    );
    expect(ender).toHaveTextContent("60%");
    expect(within(printers).getByText("Against the fleet (90%)")).toBeVisible();
    expect(within(printers).getByText(/^Success rate counts finished prints:/)).toBeVisible();
  });

  it("sorts the printers by the column chosen", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderOverview();
    const printers = await screen.findByRole("region", { name: "Printers against the fleet" });
    await within(printers).findAllByRole("row");

    // Largest first, then reversed: the printer failing most leads.
    await user.click(within(printers).getByRole("button", { name: "Success rate" }));
    await user.click(within(printers).getByRole("button", { name: "Success rate" }));

    const [, first] = within(printers).getAllByRole("row");
    expect(first).toHaveTextContent("Ender 3 V3");
  });

  it("names the printer a failure cause comes from", async () => {
    renderOverview();

    const causes = await screen.findByRole("region", { name: "Failure causes" });
    expect(await within(causes).findByText("Adhesion")).toBeVisible();
    expect(within(causes).getByText("Only Ender 3 V3")).toBeVisible();
  });

  it("keeps the legacy overview without the analytics projection", async () => {
    const onFallbackChange = vi.fn<(showing: boolean) => void>();
    renderApp(
      <OverviewDashboard
        range={{ kind: "preset", preset: "7d" }}
        currency="EUR"
        fallback={<p>Legacy overview</p>}
        onFallbackChange={onFallbackChange}
      />,
      { routes: { [SERIES]: json({ status: "unavailable", reason: "disabled" }) } },
    );

    expect(await screen.findByText("Legacy overview")).toBeVisible();
    await waitFor(() => expect(onFallbackChange).toHaveBeenLastCalledWith(true));
  });

  it("reads all history from the catalog, with nothing to compare against", async () => {
    renderOverview(ROUTES, "all");

    const summary = await summaryStrip();
    expect(await within(summary).findByText("Completed prints")).toBeVisible();
    expect(within(summary).queryByText(/vs the period before/)).toBeNull();
    expect(screen.queryByText("Legacy overview")).toBeNull();
  });

  it("offers a retry when a panel cannot be read", async () => {
    const { route } = renderOverview({
      ...ROUTES,
      [`${SERIES}print_hours/series`]: json({ detail: "boom" }, 500),
    });
    await screen.findByText("This panel could not be loaded.");
    route({ [`${SERIES}print_hours/series`]: ROUTES[`${SERIES}print_hours/series`] });

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await within(await summaryStrip()).findByText(reading("9.00 EUR"))).toBeVisible();
  });

  it("adds a panel to the user's own overview", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { requests } = renderOverview({
      ...ROUTES,
      [`PUT ${LAYOUT}`]: (_url, init) =>
        json({ panels: JSON.parse(String(init?.body)).panels, customized: true }),
    });

    await user.click(await screen.findByRole("button", { name: "Add panels" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Add panels" }));
    await user.click(dialog.getByRole("button", { name: /Cost/ }));
    await user.click(dialog.getByRole("checkbox", { name: "Filament cost per completed print" }));
    await user.click(dialog.getByRole("button", { name: "Add 1 panel" }));

    await waitFor(() => {
      const saved = requests().find((call) => call.method === "PUT");
      expect(
        JSON.parse(saved?.body ?? "{}").panels.map((panel: DashboardPanel) => panel.kind),
      ).toEqual(["summary", "trend", "failure_causes", "printers", "catalog"]);
    });
  });

  it("returns a changed overview to the default panels", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { requests } = renderOverview({
      ...ROUTES,
      [`GET ${LAYOUT}`]: json({ panels: DEFAULT.slice(2, 3), customized: true }),
      [`DELETE ${LAYOUT}`]: json({ panels: DEFAULT, customized: false }),
    });

    await user.click(await screen.findByRole("button", { name: "Reset to default" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Reset the overview?" }));
    await user.click(dialog.getByRole("button", { name: "Reset to default" }));

    expect(await screen.findByRole("region", { name: "Printers against the fleet" })).toBeVisible();
    expect(requests().some((call) => call.method === "DELETE")).toBe(true);
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Reset to default" })).toBeNull(),
    );
  });

  it("offers no reset while the overview is the default", async () => {
    renderOverview();

    await screen.findByRole("region", { name: "Failure causes" });
    expect(screen.queryByRole("button", { name: "Reset to default" })).toBeNull();
  });
});
