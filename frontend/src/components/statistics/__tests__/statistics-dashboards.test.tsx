/** A user's dashboards: made, filled from "Add panels", and changed from each panel's header. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { StatisticsDashboards } from "@/components/statistics/statistics-dashboards";
import type { Dashboard, DashboardPanel } from "@/lib/api/dashboards";
import { costDashboardText as t, costMetricLabel } from "@/lib/dashboard-panels";
import { aPrinter } from "@/test-support/factories";
import { watchDownloads } from "@/test-support/downloads";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import { reading } from "@/test-support/readings";

const BASE = "/api/v1/analytics/dashboards";

function dashboard(id: number, name: string, panels: DashboardPanel[] = []): Dashboard {
  return {
    id,
    name,
    panels,
    created_at: "2026-03-01T00:00:00Z",
    updated_at: "2026-03-01T00:00:00Z",
  };
}

const CAUSES: DashboardPanel = {
  id: "causes",
  kind: "failure_causes",
  sort_by: "value",
  direction: "desc",
  collection_id: null,
  material_type: null,
  printer_id: null,
  width: 1,
};
const PRINTS: DashboardPanel = {
  id: "prints",
  kind: "trend",
  collection_id: null,
  material_type: null,
  measure: "completed_prints",
  step: "day",
  chart: "line",
  printer_id: null,
  width: 2,
};
const HOURS: DashboardPanel = {
  id: "hours",
  kind: "figure",
  collection_id: null,
  material_type: null,
  measure: "print_hours",
  printer_id: null,
  width: 1,
};

function cause(category: string, failed: number) {
  return {
    keys: { failure_category: category },
    n: failed,
    values: { failed: { value: failed, n: failed } },
  };
}

function changesOf(body: string) {
  const { expected_updated_at: _version, ...change } = JSON.parse(body);
  return change;
}

/** Echo a PATCH back as the stored dashboard, as the server does. */
function patched(base: Dashboard) {
  return (_url: string, init?: RequestInit) => json({ ...base, ...JSON.parse(String(init?.body)) });
}

function renderDashboards(
  list: Dashboard[],
  routes: RouteTable = {},
  at = "/statistics?tab=dashboards",
  auth?: ReturnType<typeof memberSession>,
) {
  return renderApp(
    <StatisticsDashboards range={{ kind: "preset", preset: "30d" }} currency="EUR" />,
    {
      at,
      ...(auth && { auth }),
      routes: {
        [`GET ${BASE}`]: json(list),
        "GET /api/v1/printers": json([
          aPrinter({ id: 4, name: "Ender" }),
          aPrinter({ id: 5, name: "Voron" }),
        ]),
        "GET /api/v1/analytics/metrics/failures_by_printer": json({
          rows: [
            { ...cause("clog", 2), keys: { printer_id: 5, failure_category: "clog" } },
            { ...cause("adhesion", 3), keys: { printer_id: 4, failure_category: "adhesion" } },
            { ...cause("adhesion", 2), keys: { printer_id: 5, failure_category: "adhesion" } },
          ],
          labels: { printers: { "4": "Ender", "5": "Voron" }, models: {}, collections: {} },
        }),
        "GET /api/v1/analytics/metrics/print_outcomes/series": json({ rows: [] }),
        "GET /api/v1/analytics/metrics/print_hours/series": (url: string) => {
          // The figure reads this period and the one before; only this one starts within a month.
          const from = new URL(url, window.location.origin).searchParams.get("from") ?? "";
          const current = Date.parse(from) > Date.now() - 31 * 86_400_000;
          return json({
            rows: [
              {
                keys: { bucket: "2026-03-01" },
                n: 1,
                values: { print_hours: { value: current ? 30 : 20, n: 4 } },
              },
            ],
          });
        },
        ...routes,
      },
    },
  );
}

function patches(requests: () => { method: string; url: string; body: string }[]) {
  return requests()
    .filter((call) => call.method === "PATCH")
    .map((call) => changesOf(call.body));
}

describe("StatisticsDashboards", () => {
  it("offers to make the first dashboard", async () => {
    const user = userEvent.setup();
    const created = dashboard(7, "Morning check");
    const { requests } = renderDashboards([], { [`POST ${BASE}`]: json(created, 201) });

    await user.click(await screen.findByRole("button", { name: "Create dashboard" }));
    const dialog = within(await screen.findByRole("dialog", { name: "New dashboard" }));
    await user.type(dialog.getByRole("textbox", { name: "Name" }), "Morning check");
    await user.click(dialog.getByRole("button", { name: "Create dashboard" }));

    expect(await screen.findByRole("dialog", { name: "Add panels" })).toBeVisible();
    expect(requests().find((call) => call.method === "POST")?.body).toBe(
      JSON.stringify({ name: "Morning check", panels: [] }),
    );
  });

  it("says when the name is already one of the user's dashboards", async () => {
    const user = userEvent.setup();
    renderDashboards([dashboard(1, "Costs", [CAUSES])], {
      [`POST ${BASE}`]: json({ detail: "dashboard_name_exists" }, 409),
    });

    await user.click(await screen.findByRole("button", { name: "New" }));
    await user.click(await screen.findByRole("menuitem", { name: "New dashboard" }));
    const dialog = within(await screen.findByRole("dialog", { name: "New dashboard" }));
    await user.type(dialog.getByRole("textbox", { name: "Name" }), "Costs");
    await user.click(dialog.getByRole("button", { name: "Create dashboard" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "You already have a dashboard with this name.",
    );
  });

  it("opens the dashboard named in the address", async () => {
    renderDashboards(
      [dashboard(1, "Costs", [HOURS]), dashboard(2, "Quality", [CAUSES])],
      {},
      "/statistics?tab=dashboards&dashboard=2",
    );

    expect(await screen.findByRole("tab", { name: "Quality" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(await screen.findByRole("region", { name: "Failure causes" })).toBeVisible();
  });

  it("draws each panel from the catalog", async () => {
    renderDashboards([dashboard(1, "Quality", [CAUSES])]);

    const causes = within(await screen.findByRole("list", { name: "Failure causes" }));
    expect((await causes.findAllByRole("listitem")).map((item) => item.textContent)).toEqual([
      "1Adhesion5Mostly Ender · 3 of 5",
      "2Nozzle clog2Only Voron",
    ]);
  });

  it("adds the panels checked in Add panels", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Add panels" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Add panels" }));
    await user.click(dialog.getByRole("button", { name: /Quality/ }));
    await user.click(dialog.getByRole("checkbox", { name: "Success rate by printer" }));
    await user.click(dialog.getByRole("button", { name: "Add 1 panel" }));

    await waitFor(() => expect(patches(requests)).toHaveLength(1));
    expect(patches(requests)[0].panels.slice(1)).toEqual([
      expect.objectContaining({
        kind: "by_printer",
        sort_by: "value",
        direction: "desc",
        collection_id: null,
        material_type: null,
        measure: "success_rate",
        width: 1,
      }),
    ]);
  });

  it("finds a panel by name across topics", async () => {
    const user = userEvent.setup();
    renderDashboards([dashboard(1, "Quality", [CAUSES])]);

    await user.click(await screen.findByRole("button", { name: "Add panels" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Add panels" }));
    await user.type(dialog.getByRole("searchbox", { name: "Search panels" }), "material");

    expect(dialog.getAllByRole("checkbox").map((box) => box.closest("label")?.textContent)).toEqual(
      [expect.stringContaining("Material use")],
    );
  });

  it("regroups a panel from its header", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Production", [PRINTS]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Edit Completed prints by day" }));
    await user.click(screen.getByRole("button", { name: "Group: by day" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "by week" }));

    await waitFor(() => expect(patches(requests)).toHaveLength(1));
    expect(patches(requests)[0].panels).toEqual([{ ...PRINTS, step: "week" }]);
  });

  it("narrows a panel to one printer", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Edit Failure causes" }));
    await user.click(screen.getByRole("button", { name: "Printer: All printers" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Voron" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([{ panels: [{ ...CAUSES, printer_id: 5 }] }]),
    );
  });

  it("reads the printer list again after a failed read", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { route } = renderDashboards([base], {
      "GET /api/v1/printers": json({ detail: "boom" }, 500),
    });

    await user.click(await screen.findByRole("button", { name: "Edit Failure causes" }));
    await user.click(screen.getByRole("button", { name: "Printer: All printers" }));
    expect(screen.queryByRole("menuitemradio", { name: "Voron" })).toBeNull();

    route({ "GET /api/v1/printers": json([aPrinter({ id: 5, name: "Voron" })]) });
    await user.click(
      await screen.findByRole("menuitem", { name: "Couldn't load this list. Retry" }),
    );

    expect(await screen.findByRole("menuitemradio", { name: "Voron" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Couldn't load this list. Retry" })).toBeNull();
  });

  it("draws a trend as bars", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Production", [PRINTS]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Edit Completed prints by day" }));
    await user.click(screen.getByRole("radio", { name: "Bars" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([{ panels: [{ ...PRINTS, chart: "bars" }] }]),
    );
  });

  it("keys the average of finished columns beside the week still running", async () => {
    const day = (back: number) => {
      const date = new Date();
      date.setDate(date.getDate() - back);
      return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
    };
    const week = (back: number, completed: number) => ({
      keys: { bucket: day(back) },
      n: completed,
      values: { completed: { value: completed, n: completed } },
    });
    renderDashboards([dashboard(1, "Production", [{ ...PRINTS, chart: "bars", step: "week" }])], {
      "GET /api/v1/analytics/metrics/print_outcomes/series": json({
        rows: [week(21, 3), week(14, 5), week(7, 4), week(0, 2)],
      }),
    });

    const panel = await screen.findByRole("region", { name: "Completed prints by week" });
    // The running week's 2 stays out of the average: (3 + 5 + 4) / 3.
    expect(await within(panel).findByText("Average 4")).toBeVisible();
    expect(within(panel).getByText(/\(so far\)$/)).toBeVisible();
  });

  it("saves each change against the version the one before it stored", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    let version = 0;
    const { requests } = renderDashboards([base], {
      [`PATCH ${BASE}/1`]: (_url: string, init?: RequestInit) => {
        version += 1;
        const { panels } = changesOf(String(init?.body));
        return json({ ...base, panels, updated_at: `2026-03-01T00:00:0${version}Z` });
      },
    });

    for (const order of ["Smallest first", "Largest first"]) {
      await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
      await user.click(await screen.findByRole("menuitemradio", { name: order }));
    }

    await waitFor(() => expect(patches(requests)).toHaveLength(2));
    expect(
      requests()
        .filter((call) => call.method === "PATCH")
        .map((call) => JSON.parse(call.body).expected_updated_at),
    ).toEqual(["2026-03-01T00:00:00Z", "2026-03-01T00:00:01Z"]);
  });

  it("shows the stored panels when an assistant changed the dashboard first", async () => {
    const user = userEvent.setup();
    const { route } = renderDashboards([dashboard(1, "Quality", [CAUSES])], {
      [`PATCH ${BASE}/1`]: json({ detail: "dashboard_changed" }, 409),
    });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    route({ [`GET ${BASE}`]: json([dashboard(1, "Quality", [HOURS])]) });
    await user.click(await screen.findByRole("menuitemradio", { name: "Smallest first" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This dashboard was changed somewhere else",
    );
    expect(
      await screen.findByRole("region", { name: "Print hours over the period" }),
    ).toBeVisible();
    expect(screen.queryByRole("region", { name: "Failure causes" })).toBeNull();
  });

  it("downloads a dashboard as a file named after it", async () => {
    const user = userEvent.setup();
    const file = { format: "printstash.statistics-dashboard", version: 1, name: "Quality" };
    const saved = watchDownloads();
    renderDashboards([dashboard(1, "Quality", [CAUSES])], {
      [`GET ${BASE}/1/export`]: json(file),
    });

    await user.click(await screen.findByRole("button", { name: "Dashboard actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Export" }));

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]?.name).toBe("Quality.json");
    expect(JSON.parse(await saved[0]!.blob.text())).toEqual(file);
  });

  it("opens an imported dashboard", async () => {
    const user = userEvent.setup();
    const { requests } = renderDashboards([dashboard(1, "Costs", [HOURS])], {
      [`POST ${BASE}/import/preview`]: json({
        name: "Quality",
        panels: [CAUSES],
        printers: [],
        collections: [],
      }),
      [`POST ${BASE}/import`]: json(dashboard(2, "Quality", [CAUSES]), 201),
    });

    await user.click(await screen.findByRole("button", { name: "New" }));
    await user.click(await screen.findByRole("menuitem", { name: "Import dashboard" }));
    await user.upload(
      await screen.findByLabelText("Dashboard file"),
      new File(["{}"], "quality.json", { type: "application/json" }),
    );
    await user.click(await screen.findByRole("button", { name: "Import" }));

    expect(await screen.findByRole("tab", { name: "Quality" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(requests().some(({ url }) => url === `${BASE}/import`)).toBe(true);
  });

  it("returns to the menu that opened the import", async () => {
    const user = userEvent.setup();
    renderDashboards([dashboard(1, "Costs", [HOURS])]);

    await user.click(await screen.findByRole("button", { name: "New" }));
    await user.click(await screen.findByRole("menuitem", { name: "Import dashboard" }));
    expect(screen.queryByRole("tab", { name: "Costs" })).toBeNull();
    await user.click(await screen.findByRole("button", { name: "Dashboards" }));

    expect(await screen.findByRole("tab", { name: "Costs" })).toBeVisible();
    expect(screen.getByRole("button", { name: "New" })).toHaveFocus();
  });

  it("offers the import before the first dashboard exists", async () => {
    const user = userEvent.setup();
    renderDashboards([]);

    await user.click(await screen.findByRole("button", { name: "Import dashboard" }));

    expect(await screen.findByRole("heading", { name: "Import dashboard" })).toHaveFocus();
  });

  it("moves a panel later from its menu", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Mixed", [CAUSES, HOURS]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    await user.click(await screen.findByRole("menuitem", { name: "Move later" }));

    await waitFor(() =>
      expect(patches(requests)[0].panels.map((panel: DashboardPanel) => panel.id)).toEqual([
        "hours",
        "causes",
      ]),
    );
  });

  it("keeps the order a list is sorted in from its menu", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Smallest first" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([{ panels: [{ ...CAUSES, direction: "asc" }] }]),
    );
    const causes = within(await screen.findByRole("list", { name: "Failure causes" }));
    expect((await causes.findAllByRole("listitem"))[0]).toHaveTextContent("Nozzle clog");
  });

  it("widens a panel from its menu", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { requests } = renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Full width" }));

    await waitFor(() => expect(patches(requests)).toEqual([{ panels: [{ ...CAUSES, width: 3 }] }]));
  });

  it("removes a panel from its menu", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Mixed", [CAUSES, HOURS]);
    renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    await user.click(await screen.findByRole("menuitem", { name: "Remove panel" }));

    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Failure causes" })).toBeNull(),
    );
  });

  it("puts the stored panels back when a change is refused", async () => {
    const user = userEvent.setup();
    renderDashboards([dashboard(1, "Mixed", [CAUSES, HOURS])], {
      [`PATCH ${BASE}/1`]: json({ detail: "boom" }, 500),
    });

    await user.click(await screen.findByRole("button", { name: "Actions for Failure causes" }));
    await user.click(await screen.findByRole("menuitem", { name: "Remove panel" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("could not be saved");
    expect(await screen.findByRole("region", { name: "Failure causes" })).toBeVisible();
  });

  it("deletes a dashboard once confirmed", async () => {
    const user = userEvent.setup();
    const { requests } = renderDashboards([dashboard(1, "Costs", [HOURS])], {
      [`DELETE ${BASE}/1`]: new Response(null, { status: 204 }),
    });

    await user.click(await screen.findByRole("button", { name: "Dashboard actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete dashboard" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Delete “Costs”?" }));
    await user.click(dialog.getByRole("button", { name: "Delete dashboard" }));

    await waitFor(() =>
      expect(requests().some((call) => call.method === "DELETE" && call.url === `${BASE}/1`)).toBe(
        true,
      ),
    );
  });

  it("renames a dashboard", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Costs", [HOURS]);
    renderDashboards([base], { [`PATCH ${BASE}/1`]: patched(base) });

    await user.click(await screen.findByRole("button", { name: "Dashboard actions" }));
    await user.click(await screen.findByRole("menuitem", { name: "Rename" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Rename dashboard" }));
    const name = dialog.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Monthly costs");
    await user.click(dialog.getByRole("button", { name: "Rename" }));

    expect(
      await screen.findByRole("tab", { name: "Monthly costs", selected: true }),
    ).toBeInTheDocument();
  });

  it("shows a figure against the period before", async () => {
    renderDashboards([dashboard(1, "Production", [HOURS])]);

    const panel = within(
      await screen.findByRole("region", { name: "Print hours over the period" }),
    );
    expect(await panel.findByText(reading("30 h"))).toBeVisible();
    expect(panel.getByText("+50%")).toBeVisible();
  });

  it("draws a catalog panel with the names its report gives", async () => {
    const panel: DashboardPanel = {
      id: "models",
      kind: "catalog",
      sort_by: "value",
      direction: "desc",
      metric: "top_models",
      printer_id: null,
      collection_id: null,
      material_type: null,
      width: 1,
    };
    renderDashboards([dashboard(1, "Library", [panel])], {
      "GET /api/v1/analytics/metrics/top_models": json({
        rows: [
          { keys: { model_id: 5 }, n: 1, values: { completed: { value: 58, n: 1 } } },
          { keys: { model_id: 9 }, n: 1, values: { completed: { value: 12, n: 1 } } },
        ],
        labels: { printers: {}, models: { "5": "Benchy" }, collections: {} },
      }),
    });

    const list = within(await screen.findByRole("list", { name: "Most printed Models" }));
    expect((await list.findAllByRole("listitem")).map((item) => item.textContent)).toEqual([
      "1Benchy58",
      "2Removed Model12",
    ]);
    expect(list.getByRole("link", { name: "Benchy" })).toHaveAttribute("href", "/models/5");
  });

  it("says when no print of the period belongs to a library Model", async () => {
    const panel: DashboardPanel = {
      id: "models",
      kind: "catalog",
      sort_by: "value",
      direction: "desc",
      metric: "top_models",
      printer_id: null,
      collection_id: null,
      material_type: null,
      width: 1,
    };
    renderDashboards([dashboard(1, "Library", [panel])], {
      "GET /api/v1/analytics/metrics/top_models": json({
        rows: [],
        labels: { printers: {}, models: {}, collections: {} },
      }),
    });

    const region = within(await screen.findByRole("region", { name: "Most printed Models" }));
    expect(
      await region.findByText("No print in this period belongs to a Model in the library."),
    ).toBeVisible();
  });

  it("asks for the rows a library list draws, in the panel's order", async () => {
    const user = userEvent.setup();
    const panel: DashboardPanel = {
      id: "models",
      kind: "catalog",
      sort_by: "value",
      direction: "desc",
      metric: "top_models",
      printer_id: null,
      collection_id: null,
      material_type: null,
      width: 1,
    };
    const base = dashboard(1, "Library", [panel]);
    const model = (id: number, completed: number) =>
      json({
        rows: [{ keys: { model_id: id }, n: 1, values: { completed: { value: completed, n: 1 } } }],
        labels: { printers: {}, models: { "5": "Benchy", "9": "Clip" }, collections: {} },
        ranking: { groups: 20_000, total: 50_000, largest: 58 },
      });
    const { requests } = renderDashboards([base], {
      [`PATCH ${BASE}/1`]: patched(base),
      "GET /api/v1/analytics/metrics/top_models": (url: string) =>
        url.includes("direction=asc") ? model(9, 1) : model(5, 58),
    });
    const list = await screen.findByRole("list", { name: "Most printed Models" });
    expect(await within(list).findByText("Benchy")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Actions for Most printed Models" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Smallest first" }));

    expect(await screen.findByText("Clip")).toBeVisible();
    const orders = requests()
      .filter(({ url }) => url.includes("/metrics/top_models"))
      .map(({ url }) => new URL(url, window.location.origin).searchParams)
      .map((query) => [query.get("limit"), query.get("sort_by"), query.get("direction")]);
    expect(orders).toEqual([
      ["8", null, "desc"],
      ["8", null, "asc"],
    ]);
  });

  it("counts the unprinted Models it leaves out from the whole library", async () => {
    const panel: DashboardPanel = {
      id: "unprinted",
      kind: "catalog",
      sort_by: "value",
      direction: "asc",
      metric: "unprinted_models",
      printer_id: null,
      collection_id: null,
      material_type: null,
      width: 1,
    };
    const ids = Array.from({ length: 8 }, (_, index) => index + 1);
    const { requests } = renderDashboards([dashboard(1, "Library", [panel])], {
      "GET /api/v1/analytics/metrics/unprinted_models": json({
        rows: ids.map((id) => ({
          keys: { model_id: id },
          n: 1,
          values: { completed: { value: 0, n: 1 } },
        })),
        labels: {
          printers: {},
          models: Object.fromEntries(ids.map((id) => [String(id), `Clip ${id}`])),
          collections: {},
        },
        ranking: { groups: 81_400, total: null, largest: null },
      }),
    });

    const list = within(await screen.findByRole("list", { name: "Never printed" }));
    const items = (await list.findAllByRole("listitem")).map((item) => item.textContent);
    expect(items[0]).toBe("Clip 1");
    expect(items).toHaveLength(9);
    expect(items[8]).toMatch(/81392/);
    const read = requests().find(({ url }) => url.includes("unprinted_models"));
    expect(read?.url).toMatch(/limit=8&sort_by=name&direction=asc/);
  });

  it("says when a panel is for administrators only", async () => {
    const panel: DashboardPanel = {
      id: "wait",
      kind: "catalog",
      sort_by: "value",
      direction: "desc",
      metric: "queue_wait",
      printer_id: null,
      collection_id: null,
      material_type: null,
      width: 1,
    };
    renderDashboards([dashboard(1, "Fleet", [panel])], {
      "GET /api/v1/analytics/metrics/queue_wait": json({ detail: "forbidden" }, 403),
    });

    expect(await screen.findByText("Only administrators can read this panel.")).toBeVisible();
  });

  it("narrows a panel to a collection from its header", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Quality", [CAUSES]);
    const { requests } = renderDashboards([base], {
      [`PATCH ${BASE}/1`]: patched(base),
      "GET /api/v1/collections/search": json({
        items: [{ id: 3, display_path: "Parts/Brackets" }],
        next_cursor: null,
      }),
    });

    await user.click(await screen.findByRole("button", { name: "Edit Failure causes" }));
    await user.click(screen.getByRole("button", { name: "Collection: All collections" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Parts/Brackets" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([{ panels: [{ ...CAUSES, collection_id: 3 }] }]),
    );
    await waitFor(() =>
      expect(
        requests().some(
          ({ url }) =>
            url.startsWith("/api/v1/analytics/metrics/failures_by_printer") &&
            url.includes("collection_id=3"),
        ),
      ).toBe(true),
    );
  });

  it("offers the fleet panels only to administrators", async () => {
    const user = userEvent.setup();
    renderDashboards([dashboard(1, "Mine", [CAUSES])], {}, undefined, memberSession());

    await user.click(await screen.findByRole("button", { name: "Add panels" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Add panels" }));
    await user.click(dialog.getByRole("button", { name: /Fleet/ }));

    expect(dialog.getAllByRole("checkbox").map((box) => box.getAttribute("aria-label"))).toEqual([
      "Printer utilization",
    ]);
  });

  it("adds a cost panel from its settings-only template", async () => {
    const user = userEvent.setup();
    const base = dashboard(1, "Costs");
    const { requests } = renderDashboards([base], {
      [`PATCH ${BASE}/1`]: patched(base),
      "GET /api/v1/cost-reports": json({ detail: "not_authenticated" }, 403),
    });

    await user.click(
      await screen.findAllByRole("button", { name: "Add panels" }).then(([first]) => first),
    );
    const dialog = within(await screen.findByRole("dialog", { name: "Add panels" }));
    await user.click(dialog.getByRole("button", { name: /^Cost/ }));
    await user.click(dialog.getByRole("checkbox", { name: costMetricLabel("period_expenses") }));
    expect(requests().filter(({ url }) => url.startsWith("/api/v1/cost-reports"))).toEqual([]);
    await user.click(dialog.getByRole("button", { name: "Add 1 panel" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([
        {
          panels: [
            {
              id: expect.any(String),
              kind: "cost_report",
              metric: "period_expenses",
              scope: "global",
              days: 30,
              width: 1,
              currency: "EUR",
              timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
            },
          ],
        },
      ]),
    );
  });

  it("edits the report configuration as one replacement", async () => {
    const user = userEvent.setup();
    const panel = {
      id: "delivery",
      kind: "cost_report",
      metric: "delivery",
      scope: "global",
      days: 30,
      width: 1,
      currency: "EUR",
      timezone: "UTC",
    } as const;
    const base = dashboard(1, "Costs", [panel]);
    const { requests } = renderDashboards([base], {
      [`PATCH ${BASE}/1`]: patched(base),
      "GET /api/v1/cost-reports": json({ detail: "report_unavailable" }, 500),
    });

    await user.click(
      await screen.findByRole("button", { name: `Edit ${costMetricLabel("delivery")}` }),
    );
    await user.selectOptions(
      screen.getByRole("combobox", { name: t("costDashboards.metric") }),
      "loss",
    );
    const days = screen.getByRole("spinbutton", { name: t("costDashboards.days") });
    await user.clear(days);
    await user.type(days, "12");
    const currency = screen.getByRole("textbox", { name: t("costDashboards.currency") });
    await user.clear(currency);
    await user.type(currency, "kwd");
    const timezone = screen.getByRole("textbox", { name: t("costDashboards.timezone") });
    await user.clear(timezone);
    await user.type(timezone, "Asia/Kuwait");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(patches(requests)).toEqual([
        {
          panels: [
            { ...panel, metric: "loss", days: 12, currency: "KWD", timezone: "Asia/Kuwait" },
          ],
        },
      ]),
    );
  });
});
