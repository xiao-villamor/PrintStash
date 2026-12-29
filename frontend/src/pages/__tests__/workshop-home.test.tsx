/** Home presents independently authorized workshop reads through the normal application links. */
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { rememberVaultView } from "@/lib/last-collection";
import { SidebarNav } from "@/components/sidebar-nav";
import { AppShell } from "@/components/app-shell";
import { rememberCollectionId, setStartupPage } from "@/features/workshop-home/entry";
import type { FleetHistory } from "@/lib/api/analytics";
import type { HomeLayout, HomeWidget } from "@/lib/api/home";
import { ADDED_SIZE } from "@/features/workshop-home/grid/layout";
import type { FleetSummary, PrintStatisticsRead } from "@/types";
import type { WorkshopFleet } from "@/types/fleet-overview";
import type { InboxItem } from "@/types/inbox";
import { aUser } from "@/test-support/account";
import { aCollectionNode, aModelListItem, aVaultConfig } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";
import WorkshopHome from "@/pages/workshop-home";

const fleet: WorkshopFleet = { has_printers: false, attention: [], running: [] };
const instant = "2026-03-11T12:23:00Z";
const noPrinters: FleetSummary = {
  total_printers: 0,
  queued_jobs: 0,
  active_jobs: 0,
  draining_printers: 0,
  maintenance_printers: 0,
  attention_jobs: 0,
  printers: [],
};
type SummaryRow = FleetSummary["printers"][number];
function summaryRow(over: Partial<SummaryRow> = {}): SummaryRow {
  return {
    printer_id: 8,
    name: "Test printer",
    status: "ready",
    progress: null,
    remaining_minutes: null,
    group: null,
    loaded_slots: [],
    loaded_material_slots: [],
    nozzle_diameter_mm: 0.4,
    current_job_id: null,
    current_job_name: null,
    current_priority: null,
    next_job_id: null,
    next_job_name: null,
    next_priority: null,
    drain_mode: false,
    maintenance: false,
    pending_operator_release: false,
    failure_suspected: false,
    ...over,
  };
}
const quietWeek: FleetHistory = {
  starts_at: "2026-03-04T12:00:00Z",
  ends_at: "2026-03-11T12:00:00Z",
  t: [],
  rows: [],
};
const ADMIN_GUIDE = "printstash.home.setup.dismissed.1";
const MEMBER_GUIDE = "printstash.home.welcome.dismissed.2";

/** A month of finished jobs as `GET /api/v1/models/stats/prints` reports it. */
function month(over: Partial<PrintStatisticsRead> = {}): PrintStatisticsRead {
  return {
    period: "30d",
    start_at: "2026-02-09T12:00:00Z",
    end_at: "2026-03-11T12:00:00Z",
    total_prints: 0,
    total_cost: null,
    total_filament_g: null,
    avg_filament_g: null,
    total_print_time_s: 0,
    top_collections: [],
    top_filaments: [],
    top_models: [],
    top_printers: [],
    cost_over_time: [],
    outcomes: { failed: 0, cancelled: 0 },
    printer_failures: [],
    data_coverage: {
      recorded_time: 0,
      slicer_time: 0,
      recorded_filament: 0,
      slicer_filament: 0,
      known_cost: 0,
    },
    printer_filaments: [],
    ...over,
  };
}

const busyMonth = month({
  total_prints: 30,
  total_cost: 42.5,
  total_filament_g: 2500,
  total_print_time_s: 36_000,
  outcomes: { failed: 3, cancelled: 2 },
  cost_over_time: [
    { bucket: "2026-03-10", cost: 20, filament_g: 1200, print_count: 14 },
    { bucket: "2026-03-11", cost: 22.5, filament_g: 1300, print_count: 16 },
  ],
  top_models: [
    { model_id: 9, name: "Printed bracket", print_count: 12, total_g: 300 },
    { model_id: 4, name: "Cable clip", print_count: 7, total_g: 40 },
  ],
  top_printers: [{ printer_id: 8, name: "Test printer", print_count: 30, print_time_s: 36_000 }],
});

/** Widgets stacked one per row at their added size, as `GET /api/v1/home/layout` answers. */
function layout(...widgets: HomeWidget[]): HomeLayout {
  let y = 0;
  return {
    customized: true,
    widgets: widgets.map((widget) => {
      const placed = { widget, x: 0, y, ...ADDED_SIZE[widget] };
      y += placed.h;
      return placed;
    }),
  };
}

/** What the old fixed Home showed, which most of these tests read. */
const everyWorkshopWidget = layout(
  "print_month",
  "printers",
  "utilization",
  "continue",
  "recent_models",
  "attention",
  "most_printed",
  "printer_activity",
);

function routes(overrides: RouteTable = {}) {
  return {
    "GET /api/v1/home/layout": json(everyWorkshopWidget),
    "GET /api/v1/fleet/overview": json(fleet),
    "GET /api/v1/inbox/attention": json([]),
    "GET /api/v1/storage/write-state": json({ state: "ready" }),
    "GET /api/v1/fleet/summary": json(noPrinters),
    "GET /api/v1/analytics/fleet/history": json(quietWeek),
    "GET /api/v1/models/browse": json({
      items: [{ kind: "model", model: aModelListItem({ id: 9, name: "Printed bracket" }) }],
      total: 1,
    }),
    "GET /api/v1/models/stats/prints": json(month()),
    "GET /api/v1/config": json(aVaultConfig({ currency: "EUR" })),
    ...overrides,
  };
}

/** The first-visit guides, which the tests about the daily page put away first. */
function showGuides() {
  localStorage.removeItem(ADMIN_GUIDE);
  localStorage.removeItem(MEMBER_GUIDE);
}

describe("Workshop Home", () => {
  beforeEach(() => {
    localStorage.setItem(ADMIN_GUIDE, "true");
    localStorage.setItem(MEMBER_GUIDE, "true");
  });
  afterEach(showGuides);

  it("keeps a native Library link explicit when Home is the startup page", async () => {
    setStartupPage(1, "/home");
    try {
      renderApp(<SidebarNav />, {
        at: "/home",
        auth: adminSession({ verified: true }),
        routes: routes(),
      });
      expect(await screen.findByRole("link", { name: "Library" })).toHaveAttribute(
        "href",
        "/?type=all",
      );
    } finally {
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("updates native Library destinations immediately when the startup choice changes", async () => {
    setStartupPage(1, "/");
    try {
      renderApp(<SidebarNav />, {
        at: "/home",
        auth: adminSession({ verified: true }),
        routes: routes(),
      });
      const link = await screen.findByRole("link", { name: "Library" });
      expect(link).toHaveAttribute("href", "/");
      act(() => {
        setStartupPage(1, "/home");
      });
      expect(link).toHaveAttribute("href", "/?type=all");
    } finally {
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("returns from the Home logo to the verified canonical collection in Documents", async () => {
    rememberCollectionId(1, 23);
    rememberVaultView(1, "docs");
    try {
      renderApp(
        <AppShell>
          <WorkshopHome />
        </AppShell>,
        {
          at: "/home",
          auth: adminSession({ verified: true }),
          routes: routes({
            "GET /api/v1/collections/lookup?id=23": json({
              collection: aCollectionNode({ id: 23, name: "Current", path: "current" }),
              ancestors: [],
            }),
          }),
        },
      );
      const logo = await screen.findByRole("link", { name: "PrintStash" });
      await waitFor(() => expect(logo).toHaveAttribute("href", "/?c=current&cid=23&v=docs"));
      expect(
        within(screen.getByRole("navigation", { name: "Breadcrumbs" })).getByRole("link", {
          name: "Library",
        }),
      ).toHaveAttribute("href", "/?c=current&cid=23&v=docs");
      expect(
        within(screen.getByRole("main")).queryByRole("link", { name: "Library" }),
        "the rail already goes to the Library",
      ).not.toBeInTheDocument();
    } finally {
      localStorage.removeItem("printstash.last-verified-collection.1");
      localStorage.removeItem("printstash.last.view.1");
    }
  });

  it("keeps a denied remembered collection out of Home shell links", async () => {
    rememberCollectionId(1, 23);
    localStorage.setItem("printstash.last.collection.1", "Revoked collection");
    setStartupPage(1, "/home");
    try {
      const { requests } = renderApp(
        <AppShell>
          <WorkshopHome />
        </AppShell>,
        {
          at: "/home",
          auth: adminSession({ verified: true }),
          routes: routes({ "GET /api/v1/collections/lookup?id=23": json({}, 403) }),
        },
      );
      const logo = await screen.findByRole("link", { name: "PrintStash" });
      await waitFor(() =>
        expect(
          requests().filter(({ url }) => url.startsWith("/api/v1/collections/lookup")),
        ).toHaveLength(1),
      );
      expect(logo).toHaveAttribute("href", "/?type=all");
      expect(screen.queryByText("Revoked collection")).not.toBeInTheDocument();
    } finally {
      localStorage.removeItem("printstash.last-verified-collection.1");
      localStorage.removeItem("printstash.last.collection.1");
      localStorage.removeItem("printstash.startup-page.1");
    }
  });

  it("draws only the widgets the account's layout places", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({ "GET /api/v1/home/layout": json(layout("recent_models")) }),
    });
    const models = await screen.findByRole("region", { name: "Models" });
    expect(await within(models).findByRole("link", { name: "Printed bracket" })).toBeVisible();
    expect(within(models).getByRole("tab", { name: "Recently added" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      /^Good (morning|afternoon|evening), admin$/,
    );
    // Every other widget carries a titled header; none was placed.
    expect(screen.queryAllByRole("heading", { level: 2 })).toEqual([]);
  });

  it("holds each widget's cell while its read is out", async () => {
    const held: (() => void)[] = [];
    const later = (payload: PrintStatisticsRead | FleetSummary) => () =>
      new Promise<Response>((resolve) => held.push(() => resolve(json(payload))));
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/home/layout": json(layout("print_month", "printers")),
        "GET /api/v1/models/stats/prints": later(busyMonth),
        "GET /api/v1/fleet/summary": later({
          ...noPrinters,
          total_printers: 1,
          printers: [summaryRow()],
        }),
      }),
    });
    const summary = await screen.findByRole("region", { name: "Last 30 days" });
    const printers = screen.getByRole("region", { name: "Printers" });
    await waitFor(() => expect(held).toHaveLength(2));
    // The layout sized the cells, so an answer fills them without moving anything.
    expect(within(summary).getByRole("status", { name: "Loading…" })).toBeVisible();
    expect(within(printers).getByRole("status", { name: "Loading…" })).toBeVisible();

    act(() => held.forEach((answer) => answer()));

    expect(await within(summary).findByRole("region", { name: "Period summary" })).toBeVisible();
    const table = await within(printers).findByRole("table");
    expect(within(table).getByRole("link", { name: "Test printer" })).toHaveAttribute(
      "href",
      "/printers/8",
    );
    expect(screen.queryByRole("status", { name: "Loading…" })).not.toBeInTheDocument();
  });

  it("says what an empty widget is waiting for", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes(),
    });
    for (const [region, note] of [
      ["Last 30 days", "No prints finished in the last 30 days."],
      ["Printers", "No printers yet. Add one on the Printers page."],
      ["Printer utilization", "No printer readings this week."],
      ["Requires attention", "Nothing needs your attention."],
      ["Continue", "Open a collection in the library to come back to it here."],
    ]) {
      expect(
        await within(await screen.findByRole("region", { name: region })).findByText(note),
      ).toBeVisible();
    }
  });

  it("omits the printer setup link for a member without shared printers", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: memberSession({ verified: true }),
      routes: routes(),
    });
    const printers = within(await screen.findByRole("region", { name: "Printers" }));
    expect(await printers.findByText("No printers are shared with you.")).toBeVisible();
    expect(printers.queryByRole("link")).not.toBeInTheDocument();
  });

  it("counts the imports waiting in Inbox only when some are", async () => {
    const waiting: InboxItem = {
      id: 7,
      owner_user_id: 1,
      source_kind: "url",
      source_url: "https://example.test/model",
      display_title: "Calibration cube",
      source_hostname: "example.test",
      state: "review",
      manifest: {
        kind: "model_files",
        files: [{ id: "file-1", name: "cube.stl", size: 42, file_type: "stl" }],
        selected_ids: ["file-1"],
      },
      target_collection_id: null,
      requested_tags: [],
      data_unreadable: false,
      job_id: "job-7",
      resulting_model_id: null,
      resulting_multipart_model_id: null,
      grouping: "separate",
      results: [],
      error_code: null,
      retryable: false,
      attempt_count: 1,
      created_at: instant,
      updated_at: instant,
      completed_at: null,
      completion: null,
    };
    const empty = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/home/layout": json(layout("inbox")),
        "GET /api/v1/inbox": json([]),
      }),
    });
    const quiet = await screen.findByRole("region", { name: "Inbox" });
    expect(await within(quiet).findByText("No imports are waiting.")).toBeVisible();
    expect(within(quiet).queryByText("0")).toBeNull();
    empty.unmount();

    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/home/layout": json(layout("inbox")),
        "GET /api/v1/inbox": json([waiting]),
      }),
    });
    const busy = await screen.findByRole("region", { name: "Inbox" });
    expect(await within(busy).findByText("Calibration cube")).toBeVisible();
    expect(within(busy).getByText("1")).toBeVisible();
  });

  it("places each widget in the grid cell its layout names", async () => {
    rememberCollectionId(1, 23);
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/home/layout": json({
          customized: true,
          widgets: [
            { widget: "recent_models", x: 0, y: 1, w: 8, h: 6 },
            { widget: "continue", x: 8, y: 0, w: 4, h: 1 },
          ],
        }),
        "GET /api/v1/collections/lookup": json({
          collection: aCollectionNode({ id: 23, name: "Gridfinity", path: "Gridfinity" }),
          ancestors: [],
        }),
      }),
    });
    const continuing = await screen.findByRole("region", { name: "Continue" });
    expect(await within(continuing).findByRole("link", { name: /Gridfinity/ })).toHaveAttribute(
      "href",
      "/?c=Gridfinity&cid=23",
    );
    const models = screen.getByRole("region", { name: "Models" });
    const cell = (region: HTMLElement) => region.closest<HTMLElement>("[data-widget]")?.style;
    expect(cell(continuing)).toMatchObject({ gridColumn: "9 / span 4", gridRow: "1 / span 1" });
    expect(cell(models)).toMatchObject({ gridColumn: "1 / span 8", gridRow: "2 / span 6" });
  });

  it("summarizes the month's printing and ranks what it printed", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({ "GET /api/v1/models/stats/prints": json(busyMonth) }),
    });
    const summary = await screen.findByRole("region", { name: "Last 30 days" });
    const figures = within(summary).getByRole("region", { name: "Period summary" });
    for (const [label, value] of [
      ["Completed prints", "30"],
      ["Success rate", "90.9%"],
      ["Failed", "3"],
      ["Print time", "10h"],
      ["Filament used", "2.5 kg"],
      ["Total cost", "€42.50"],
    ]) {
      expect(within(figures).getByText(label).parentElement).toHaveTextContent(value);
    }
    expect(within(summary).getByRole("link", { name: "Statistics" })).toHaveAttribute(
      "href",
      "/statistics",
    );
    const mostPrinted = screen.getByRole("list", { name: "Most printed" });
    expect(within(mostPrinted).getByRole("link", { name: /Printed bracket/ })).toHaveAttribute(
      "href",
      "/models/9",
    );
    const printers = screen.getByRole("list", { name: "Printer activity" });
    expect(within(printers).getByRole("link", { name: /Test printer/ })).toHaveAttribute(
      "href",
      "/printers/8",
    );
  });

  it("keeps the models usable when the month's totals cannot be read", async () => {
    const { route } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/home/layout": json(layout("print_month", "recent_models")),
        "GET /api/v1/models/stats/prints": json({}, 503),
      }),
    });
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("Print totals are unavailable.");
    expect(await screen.findByRole("link", { name: "Printed bracket" })).toBeVisible();
    route({ "GET /api/v1/models/stats/prints": json(busyMonth) });
    within(failure).getByRole("button", { name: "Retry" }).click();
    expect(await screen.findByRole("region", { name: "Last 30 days" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows when each recently printed model last printed, with its success rate", async () => {
    const printed = aModelListItem({
      id: 4,
      name: "Cable clip",
      print_summary: {
        layer_height_mm: null,
        estimated_time_s: null,
        filament_weight_g: null,
        material_type: null,
        slicer_name: null,
        success_rate: 0.75,
        last_printed_at: new Date(Date.now() - 2 * 3_600_000).toISOString(),
      },
    });
    const neverPrinted = aModelListItem({ id: 5, name: "Unprinted lid" });
    const { requests } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/models/browse": (url) =>
          json({
            items: url.includes("sort=printed-desc")
              ? [
                  { kind: "model", model: printed },
                  { kind: "model", model: neverPrinted },
                ]
              : [{ kind: "model", model: aModelListItem({ id: 9, name: "Printed bracket" }) }],
          }),
      }),
    });
    const models = await screen.findByRole("region", { name: "Models" });
    await within(models).findByRole("link", { name: "Printed bracket" });
    within(models).getByRole("tab", { name: "Recently printed" }).click();
    const card = await within(models).findByRole("link", { name: /Cable clip/ });
    expect(card).toHaveAttribute("href", "/models/4");
    expect(card).toHaveTextContent("Printed 2h ago");
    expect(card).toHaveTextContent("75% success");
    // The printed order ends with models never printed; they stay in the other list.
    expect(within(models).queryByRole("link", { name: /Unprinted lid/ })).not.toBeInTheDocument();
    expect(within(models).queryByRole("link", { name: /Printed bracket/ })).not.toBeInTheDocument();
    expect(
      requests().some(
        ({ url }) => url.startsWith("/api/v1/models/browse?") && url.includes("sort=printed-desc"),
      ),
    ).toBe(true);
  });

  it("says so when nothing has been printed yet", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/models/browse": (url) =>
          json({
            items: url.includes("sort=printed-desc")
              ? [{ kind: "model", model: aModelListItem({ id: 5, name: "Unprinted lid" }) }]
              : [{ kind: "model", model: aModelListItem({ id: 9, name: "Printed bracket" }) }],
          }),
      }),
    });
    const models = await screen.findByRole("region", { name: "Models" });
    await within(models).findByRole("link", { name: "Printed bracket" });
    within(models).getByRole("tab", { name: "Recently printed" }).click();
    expect(await within(models).findByText("No printed models yet.")).toBeVisible();
  });

  it("shows each visible printer's job, progress and loaded filament", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({ ...fleet, has_printers: true }),
        "GET /api/v1/fleet/summary": json({
          ...noPrinters,
          total_printers: 3,
          active_jobs: 2,
          queued_jobs: 3,
          printers: [
            summaryRow({
              printer_id: 10,
              name: "Paused printer",
              status: "paused",
              current_job_name: "Post",
            }),
            summaryRow({ printer_id: 9, name: "Idle printer", next_job_name: "Lid" }),
            summaryRow({
              status: "printing",
              progress: 0.62,
              remaining_minutes: 95,
              current_job_name: "Gear",
              loaded_material_slots: [
                {
                  slot_key: "t0",
                  label: "T0",
                  material_type: "PETG",
                  material_brand: null,
                  spool_filament_id: null,
                  color_hex: "#FF0000",
                  spool_id: null,
                  spool_name: null,
                  remain_percent: null,
                },
              ],
            }),
          ],
        } satisfies FleetSummary),
      }),
    });
    const panel = await screen.findByRole("region", { name: "Printers" });
    expect(panel).toHaveTextContent("1 printing · 3 queued");
    const [busy, paused, idle] = within(panel).getAllByRole("row").slice(1);
    // The printing printer leads, whatever its name.
    expect(within(busy!).getByRole("link", { name: "Test printer" })).toHaveAttribute(
      "href",
      "/printers/8",
    );
    expect(busy).toHaveTextContent("Gear");
    expect(busy).toHaveTextContent("1h 35m left");
    expect(within(busy!).getByRole("progressbar", { name: "Test printer" })).toHaveAttribute(
      "aria-valuenow",
      "62",
    );
    expect(busy).toHaveTextContent("PETG");
    expect(paused).toHaveTextContent("Paused");
    expect(idle).toHaveTextContent("Next: Lid");
    expect(idle).toHaveTextContent("None loaded");
    expect(within(idle!).queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("draws the week's utilization with the Printers analytics heatmap", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/analytics/fleet/history": json({
          ...quietWeek,
          t: ["2026-03-10T00:00:00Z", "2026-03-11T00:00:00Z"],
          rows: [
            {
              printer_id: 8,
              name: "Test printer",
              utilization: [
                { printing_seconds: 0, available_seconds: 86_400, rate: 0 },
                { printing_seconds: 43_200, available_seconds: 86_400, rate: 0.5 },
              ],
              state: [],
            },
          ],
        } satisfies FleetHistory),
      }),
    });
    const printer = await screen.findByRole("link", { name: "Test printer" });
    const heatmap = screen.getByRole("region", { name: "Printer utilization" });
    expect(within(heatmap).getByRole("link", { name: "Test printer" })).toBe(printer);
    expect(printer).toHaveAttribute("href", "/printers/8?tab=telemetry");
    expect(heatmap).toHaveTextContent("50%");
  });

  it("lists only the setup steps that are left", async () => {
    showGuides();
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/models/browse": json({ items: [], total: 0 }),
        "GET /api/v1/filament-profiles": json([]),
        "GET /api/v1/admin/users": json([aUser({ id: 1 }), aUser({ id: 2, username: "maker" })]),
      }),
    });
    const setup = await screen.findByRole("region", { name: "Set up your workshop" });
    expect(setup).toHaveTextContent("1 of 6 done");
    for (const [name, href] of [
      ["Add models", "/getting-started"],
      ["Add printer", "/printers"],
      ["Add filament", "/profiles"],
      ["Open queue", "/printers?tab=queue"],
    ]) {
      expect(within(setup).getByRole("link", { name })).toHaveAttribute("href", href);
    }
    // A second account already exists, so inviting is no longer listed.
    expect(within(setup).queryByText("Invite people")).not.toBeInTheDocument();
    expect(within(setup).getAllByRole("listitem")).toHaveLength(5);
    // The steps say how to fill the library; its list says it is empty for now.
    const models = await screen.findByRole("region", { name: "Models" });
    expect(await within(models).findByText("No recent models.")).toBeVisible();
    within(setup).getByRole("button", { name: "Don’t show this" }).click();
    await waitFor(() => expect(setup).not.toBeInTheDocument());
    expect(localStorage.getItem(ADMIN_GUIDE)).toBe("true");
  });

  it("turns on nightly backups from the checklist", async () => {
    showGuides();
    const config = aVaultConfig({ automatic_backups_enabled: false });
    const { requestsWithMethod } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/config": json(config),
        "GET /api/v1/admin/users": json([aUser({ id: 1 })]),
        "PUT /api/v1/config": json({
          ...config,
          automatic_backups_enabled: true,
          edit_version: config.edit_version + 1,
        }),
      }),
    });
    const setup = await screen.findByRole("region", { name: "Set up your workshop" });

    within(setup).getByRole("button", { name: "Turn on" }).click();

    await waitFor(() =>
      expect(within(setup).queryByText("Back up every night")).not.toBeInTheDocument(),
    );
    expect(JSON.parse(requestsWithMethod("PUT")[0]!.body)).toEqual({
      automatic_backups_enabled: true,
    });
  });

  it("sends backups that never stay on this computer to their settings", async () => {
    showGuides();
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/config": json(aVaultConfig({ automatic_local_backup_enabled: false })),
        "GET /api/v1/admin/users": json([aUser({ id: 1 })]),
      }),
    });
    const setup = await screen.findByRole("region", { name: "Set up your workshop" });

    expect(within(setup).getByRole("link", { name: "Turn on" })).toHaveAttribute(
      "href",
      "/settings?section=backups",
    );
  });

  it("leaves out a setup step whose read failed", async () => {
    showGuides();
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/filament-profiles": json({}, 503),
        "GET /api/v1/admin/users": json([aUser({ id: 1 })]),
      }),
    });
    const setup = await screen.findByRole("region", { name: "Set up your workshop" });
    expect(setup).toHaveTextContent("1 of 5 done");
    expect(within(setup).queryByText("Add your filaments")).not.toBeInTheDocument();
    expect(within(setup).getByRole("link", { name: "Invite" })).toHaveAttribute(
      "href",
      "/settings?section=access",
    );
  });

  it("keeps the other setup steps when the library cannot be read", async () => {
    showGuides();
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/models/browse": json({}, 503),
        "GET /api/v1/filament-profiles": json([]),
        "GET /api/v1/admin/users": json([aUser({ id: 1 })]),
      }),
    });
    const setup = await screen.findByRole("region", { name: "Set up your workshop" });
    expect(within(setup).queryByText("Add your first models")).not.toBeInTheDocument();
    expect(within(setup).getByRole("link", { name: "Add printer" })).toBeVisible();
  });

  it("drops the setup checklist once every step is done", async () => {
    showGuides();
    const printedAt = new Date(Date.now() - 3_600_000).toISOString();
    const { requests } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/config": json(aVaultConfig({ automatic_backups_enabled: true })),
        "GET /api/v1/fleet/overview": json({ ...fleet, has_printers: true }),
        "GET /api/v1/filament-profiles": json([{ id: 1, name: "PLA" }]),
        "GET /api/v1/admin/users": json([aUser({ id: 1 }), aUser({ id: 2 })]),
        "GET /api/v1/models/browse": json({
          items: [
            {
              kind: "model",
              model: aModelListItem({
                id: 9,
                name: "Printed bracket",
                print_summary: {
                  layer_height_mm: null,
                  estimated_time_s: null,
                  filament_weight_g: null,
                  material_type: null,
                  slicer_name: null,
                  success_rate: 1,
                  last_printed_at: printedAt,
                },
              }),
            },
          ],
          total: 1,
        }),
      }),
    });
    await screen.findByRole("link", { name: /Printed bracket/ });
    await waitFor(() =>
      expect(requests().some(({ url }) => url.startsWith("/api/v1/admin/users"))).toBe(true),
    );
    await waitFor(() =>
      expect(requests().some(({ url }) => url.includes("sort=printed-desc"))).toBe(true),
    );
    expect(screen.queryByRole("region", { name: "Set up your workshop" })).not.toBeInTheDocument();
  });

  it("welcomes a member with the places their access reaches", async () => {
    showGuides();
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: memberSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({ ...fleet, has_printers: true }),
        "GET /api/v1/collections/search": json({ items: [], next_cursor: null }),
        "GET /api/v1/models/browse": json({ items: [], total: 0 }),
      }),
    });
    const welcome = await screen.findByRole("region", { name: "Welcome to PrintStash" });
    expect(within(welcome).getByRole("link", { name: "Open library" })).toHaveAttribute(
      "href",
      "/?type=all",
    );
    expect(within(welcome).getByRole("link", { name: "Search" })).toHaveAttribute(
      "href",
      "/search",
    );
    expect(await within(welcome).findByRole("link", { name: "Printers" })).toHaveAttribute(
      "href",
      "/printers",
    );
    // Without an editable collection there is nowhere to upload to.
    expect(within(welcome).queryByRole("link", { name: "Upload" })).not.toBeInTheDocument();
    expect(
      await within(welcome).findByText(
        "Nothing is shared with you yet. Ask an administrator for access to a collection.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("region", { name: "Set up your workshop" })).not.toBeInTheDocument();
    within(welcome).getByRole("button", { name: "Don’t show this" }).click();
    await waitFor(() => expect(welcome).not.toBeInTheDocument());
    expect(localStorage.getItem(MEMBER_GUIDE)).toBe("true");
  });

  it("uses the current collection path after looking up its remembered identity", async () => {
    rememberCollectionId(1, 23);
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/collections/lookup": json({
          collection: aCollectionNode({ id: 23, name: "New name", path: "New-path" }),
          ancestors: [],
        }),
      }),
    });
    expect(await screen.findByRole("link", { name: /New name/ })).toHaveAttribute(
      "href",
      "/?c=New-path&cid=23",
    );
  });

  it("links a restricted incident to its permitted printer", async () => {
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({
          has_printers: true,
          running: [],
          attention: [
            {
              kind: "blocked",
              updated_at: instant,
              printer: { id: 8, name: "Test printer" },
              job: { id: 88, state: "queued", model: null },
            },
          ],
        } satisfies WorkshopFleet),
      }),
    });
    expect(await screen.findByRole("link", { name: /Test printer/ })).toHaveAttribute(
      "href",
      "/printers/8",
    );
    expect(screen.queryByRole("link", { name: /print job/i })).not.toBeInTheDocument();
  });

  it("identifies each authorized queued incident on the same printer", async () => {
    const printer = { id: 8, name: "Test printer" };
    renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({
        "GET /api/v1/fleet/overview": json({
          has_printers: true,
          running: [],
          attention: [
            {
              kind: "blocked",
              updated_at: instant,
              printer,
              job: { id: 88, state: "queued", model: { id: 2, name: "Gear", thumbnail_url: null } },
            },
            {
              kind: "blocked",
              updated_at: instant,
              printer,
              job: { id: 89, state: "queued", model: { id: 3, name: "Case", thumbnail_url: null } },
            },
          ],
        } satisfies WorkshopFleet),
      }),
    });
    expect(await screen.findByRole("link", { name: /Gear/ })).toHaveAttribute(
      "href",
      "/printers?tab=queue&job=88",
    );
    expect(await screen.findByRole("link", { name: /Case/ })).toHaveAttribute(
      "href",
      "/printers?tab=queue&job=89",
    );
  });

  it("keeps recent models usable when Inbox attention fails", async () => {
    const { route } = renderApp(<WorkshopHome />, {
      at: "/home",
      auth: adminSession({ verified: true }),
      routes: routes({ "GET /api/v1/inbox/attention": json({}, 503) }),
    });
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("Inbox attention is unavailable.");
    expect(await screen.findByRole("link", { name: /Printed bracket/ })).toHaveAttribute(
      "href",
      "/models/9",
    );
    route({ "GET /api/v1/inbox/attention": json([]) });
    within(failure).getByRole("button", { name: "Retry" }).click();
    await waitFor(() => expect(failure).not.toBeInTheDocument());
    expect(
      within(screen.getByRole("region", { name: "Requires attention" })).getByText(
        "Nothing needs your attention.",
      ),
    ).toBeVisible();
  });

  it("keeps the Home shell on bounded reads for a member", async () => {
    const { requests } = renderApp(
      <AppShell>
        <WorkshopHome />
      </AppShell>,
      {
        at: "/home",
        auth: memberSession({ verified: true }),
        routes: routes({
          "GET /api/v1/home/layout": json(layout("recent_models", "attention", "printers")),
          "GET /api/v1/collections/search": json({ items: [], next_cursor: null }),
        }),
      },
    );
    await screen.findByRole("link", { name: /Printed bracket/ }, { timeout: 5000 });
    await waitFor(() =>
      expect(requests().some(({ url }) => url.startsWith("/api/v1/collections/search?"))).toBe(
        true,
      ),
    );
    expect(requests().filter(({ url }) => url === "/api/v1/fleet/overview")).toHaveLength(1);
    const browse = requests().find(({ url }) => url.startsWith("/api/v1/models/browse?"));
    expect(browse?.url).toContain("limit=12");
    expect(
      requests().every(
        ({ url, method }) =>
          method === "GET" &&
          [
            "/api/v1/home/layout",
            "/api/v1/fleet/overview",
            "/api/v1/fleet/summary",
            "/api/v1/inbox/attention",
            "/api/v1/print-requests/summary",
            "/api/v1/models/browse?",
            "/api/v1/collections/search?",
          ].some((prefix) => url.startsWith(prefix)),
      ),
    ).toBe(true);
  });
});
