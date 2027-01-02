/** Dashboard reads obey the current administrative session. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { DashboardGrid } from "@/components/statistics/dashboard-grid";
import type { CostReportPanel } from "@/lib/api/dashboards";
import { AuthContext } from "@/lib/auth-context";
import { costDashboardText as t, costMetricLabel } from "@/lib/dashboard-panels";
import { reading } from "@/test-support/readings";
import { adminSession, json, memberSession, renderApp } from "@/test-support/render";

const path = "/api/v1/cost-reports";
const delivery: CostReportPanel = {
  id: "delivery",
  kind: "cost_report",
  metric: "delivery",
  days: 93,
  currency: "JPY",
  timezone: "Asia/Tokyo",
  scope: "global",
  width: 1,
};
const loss: CostReportPanel = { ...delivery, id: "loss", metric: "loss", currency: "EUR", days: 7 };

function readings(url: string) {
  const params = new URL(url, location.origin).searchParams;
  return json({
    cut: { ...Object.fromEntries(params), as_of: "2026-03-01T00:00:00Z" },
    days: [{ day: "2026-03-01" }],
    totals: {
      delivered: { posted_cost: "173.01", shipments: 1, units: "2" },
      manufacturing: {
        lot_count: 2,
        technical_cost: "891.25",
        accepted_units: "4",
        kwh_per_accepted_unit: "1.25",
        loss_lot_count: 1,
        loss_lot_cost: "0.00",
        failed_attempt_count: 1,
        failed_attempt_cost: null,
      },
      period_expenses: { technical_amount: "38.10", entry_count: 2, unknown_entries: 0 },
      adjustments: { posted_amount: "-5.00" },
      attempts: {
        energy: {
          known_kwh: "14.30",
          measured_kwh: "8.1234",
          estimated_kwh: "5.1766",
          manual_kwh: "1.00",
          coverage: { n: 3, eligible: 4 },
          pending_review: 1,
        },
        counter_coverage: {
          observed_seconds: "15",
          possible_seconds: "30",
          attempts: { n: 1, eligible: 2 },
        },
        power_coverage: {
          observed_seconds: null,
          possible_seconds: "30",
          attempts: { n: 0, eligible: 2 },
        },
      },
      by_outcome: {
        completed: { energy: { known_kwh: "8.1234" } },
        failed: { energy: { known_kwh: "5.1766" } },
        cancelled: { energy: { known_kwh: "1.00" } },
        unknown: { energy: { known_kwh: null }, cost_coverage: { n: 0, eligible: 0 } },
      },
    },
  });
}

function grid(panels: CostReportPanel[], admin = true) {
  return (
    <DashboardGrid
      label="Mine"
      panels={panels}
      windows={null}
      currency="USD"
      choices={{ printers: [], materials: [], collections: [], admin, failures: {} }}
      onChange={() => {}}
    />
  );
}

describe("Cost report dashboard panels", () => {
  it("reads a rolling report for the panel's currency", async () => {
    const { requests } = renderApp(grid([delivery]), { routes: { [`GET ${path}`]: readings } });

    expect(await screen.findByText(reading("¥173"))).toBeVisible();
    const [report] = requests().filter(({ url }) => url.startsWith(path));
    const params = new URL(report.url, location.origin).searchParams;
    expect(Object.fromEntries(params)).toEqual({
      currency: "JPY",
      timezone: "Asia/Tokyo",
      start: expect.any(String),
      end: expect.any(String),
    });
    expect(Date.parse(params.get("end")!) - Date.parse(params.get("start")!)).toBe(93 * 86_400_000);
  });

  it("preserves exact zero independently of an unknown amount", async () => {
    renderApp(grid([loss]), { routes: { [`GET ${path}`]: readings } });

    // A recorded zero for the loss lots; the failed attempts have no cost at all.
    const lots = await screen.findByText(`${t("costDashboards.lossLots")} (1)`);
    expect(lots.nextElementSibling).toHaveTextContent(/^€0\.00$/);
    const attempts = screen.getByText(`${t("costDashboards.lossAttempts")} (1)`);
    expect(attempts.nextElementSibling).toHaveTextContent(/^—$/);
  });

  it.each([
    // Report decimals read at plug resolution, like every other energy figure.
    ["attempt_energy", ["14.300 kWh", "8.123 kWh"]],
    ["manufacturing", ["¥891", "1.250 kWh"]],
    ["delivery", ["¥173"]],
    ["period_expenses", ["¥38", "-¥5"]],
  ] as const)("projects the %s report metric", async (metric, amounts) => {
    renderApp(grid([{ ...delivery, metric }]), { routes: { [`GET ${path}`]: readings } });

    const panel = within(screen.getByRole("region", { name: costMetricLabel(metric) }));
    expect(await panel.findByRole("link", { name: t("costDashboards.detail") })).toBeVisible();
    for (const amount of amounts) expect(panel.getAllByText(reading(amount))[0]).toBeVisible();
  });

  it.each([
    ["attempt_energy", "attemptEnergy"],
    ["manufacturing", "manufacturing"],
  ] as const)("opens the %s report on the window it read", async (metric, indicator) => {
    const { requests } = renderApp(grid([{ ...delivery, metric, days: 7, currency: "EUR" }]), {
      routes: { [`GET ${path}`]: readings },
    });

    const link = await screen.findByRole("link", { name: t("costDashboards.detail") });
    const read = new URL(requests().find(({ url }) => url.startsWith(path))!.url, location.origin);
    const opened = new URL(link.getAttribute("href")!, location.origin).searchParams;
    expect(Object.fromEntries(opened)).toEqual({
      tab: "costs",
      view: "reports",
      report: "trends",
      reportMetric: indicator,
      reportStart: read.searchParams.get("start"),
      reportEnd: read.searchParams.get("end"),
      reportZone: "Asia/Tokyo",
      reportAsOf: "2026-03-01T00:00:00Z",
      currency: "EUR",
    });
  });

  it("names both ends of a rolling window with their hours", async () => {
    renderApp(grid([delivery]), {
      routes: {
        [`GET ${path}`]: (url) =>
          readings(
            url.replace(
              /start=[^&]+&end=[^&]+/,
              "start=2026-03-01T08:40:00Z&end=2026-03-02T08:40:00Z",
            ),
          ),
      },
    });

    expect(await screen.findByText(/Mar 1, 2026, 5:40\sPM – Mar 2, 2026, 5:40\sPM/)).toBeVisible();
  });

  it.each([
    [1, "Last 24 hours · JPY"],
    [7, "Last 7 days up to now · JPY"],
  ])("describes a rolling range of %s", async (days, text) => {
    renderApp(grid([{ ...delivery, days }]), { routes: { [`GET ${path}`]: readings } });

    expect(await screen.findByText(text)).toBeVisible();
  });

  it("says how many attempts the energy covers", async () => {
    renderApp(grid([{ ...delivery, metric: "attempt_energy" }]), {
      routes: { [`GET ${path}`]: readings },
    });

    const panel = within(screen.getByRole("region", { name: costMetricLabel("attempt_energy") }));
    expect(await panel.findByText(/^3 of 4 attempts with energy/)).toBeVisible();
  });

  it("does not read a saved global panel for a member", async () => {
    const { requests } = renderApp(grid([delivery], false), {
      auth: memberSession(),
      routes: { [`GET ${path}`]: readings },
    });

    expect(await screen.findByText("Only administrators can read this panel.")).toBeVisible();
    expect(requests().filter(({ url }) => url.startsWith(path))).toEqual([]);
  });

  it("clears every panel's results on a forbidden refresh", async () => {
    const user = userEvent.setup();
    const app = renderApp(grid([delivery, loss]), { routes: { [`GET ${path}`]: readings } });
    expect(await screen.findByText(reading("¥173"))).toBeVisible();
    expect((await screen.findAllByText(reading("€0.00")))[0]).toBeVisible();
    app.route({ [`GET ${path}?currency=JPY`]: json({ detail: "admin_required" }, 403) });

    const panel = within(screen.getByRole("region", { name: costMetricLabel(delivery.metric) }));
    await user.click(panel.getByRole("button", { name: t("costDashboards.refresh") }));

    expect(await screen.findAllByText("Only administrators can read this panel.")).toHaveLength(2);
    expect(screen.queryByText(reading("¥173"))).toBeNull();
    expect(screen.queryByText(reading("€0.00"))).toBeNull();
    expect(screen.queryByRole("link", { name: t("costDashboards.detail") })).toBeNull();
    expect(app.client.getQueriesData({ queryKey: ["cost-dashboard-reports"] })).toEqual([]);
  });

  it("drops the previous session's report when the role changes", async () => {
    const admin = adminSession();
    const app = renderApp(
      <AuthContext.Provider value={admin}>{grid([delivery])}</AuthContext.Provider>,
      {
        routes: { [`GET ${path}`]: readings },
      },
    );
    expect(await screen.findByText(reading("¥173"))).toBeVisible();

    app.rerender(
      <AuthContext.Provider value={memberSession()}>
        {grid([delivery], false)}
      </AuthContext.Provider>,
    );

    expect(screen.queryByText(reading("¥173"))).toBeNull();
    expect(screen.getByText("Only administrators can read this panel.")).toBeVisible();
    expect(app.client.getQueriesData({ queryKey: ["cost-dashboard-reports"] })).toEqual([]);
  });

  it("discards a late response from an earlier filter selection", async () => {
    let finish!: (response: Response) => void;
    let staleUrl = "";
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const app = renderApp(grid([delivery]), {
      routes: {
        [`GET ${path}`]: readings,
        [`GET ${path}?currency=JPY`]: (url: string) => {
          staleUrl = url;
          return pending;
        },
      },
    });
    await waitFor(() => expect(staleUrl).not.toBe(""));
    app.rerender(grid([{ ...delivery, currency: "EUR" }]));
    expect(await screen.findByText(reading("€173.01"))).toBeVisible();

    finish(readings(staleUrl));

    await waitFor(() =>
      expect(app.client.getQueriesData({ queryKey: ["cost-dashboard-reports"] })).toHaveLength(1),
    );
    expect(screen.queryByText(reading("¥173"))).toBeNull();
  });
});
