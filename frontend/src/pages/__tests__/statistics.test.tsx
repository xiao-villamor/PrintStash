/*
 * What the library actually cost, in time and filament and money.
 *
 * Every figure here is derived from completed jobs, which makes the *period* the
 * most load-bearing control on the page: the same query over 7 days and over a
 * year produces two different answers and neither is wrong. So the period is
 * asserted on the request it produces, not on the number that comes back.
 *
 * Which widgets are shown is a per-browser preference, and it has to survive a
 * value the user could have edited by hand — a corrupted preference must fall
 * back to the default set rather than render a page with nothing on it, which
 * reads as "you have no statistics".
 *
 * The empty period is a real state rather than an error: a self-hoster who has
 * printed nothing this month should see that said, not a spinner that never
 * resolves or a grid of zeroes that looks like a bug.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StatisticsPage from "@/pages/statistics";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { queryKeys } from "@/lib/query-client";
import { json, renderApp, memberSession, type RenderAppOptions } from "@/test-support/render";
import { aPrinter, aVaultConfig } from "@/test-support/factories";
import type { PrintStatisticsRead } from "@/types";

const WIDGET_PREFERENCE_KEY = "printstash:statistics-widgets";

function statistics(over: Partial<PrintStatisticsRead> = {}): PrintStatisticsRead {
  return {
    period: "30d",
    start_at: "2026-01-01T00:00:00Z",
    end_at: "2026-01-31T00:00:00Z",
    total_prints: 12,
    outcomes: { failed: 0, cancelled: 0 },
    left_out: [],
    prints_without_model: 0,
    printer_failures: [],
    data_coverage: {
      recorded_time: 0,
      slicer_time: 0,
      recorded_filament: 0,
      slicer_filament: 0,
      known_cost: 0,
    },
    printer_filaments: [],
    total_cost: 34.5,
    total_filament_g: 900,
    avg_filament_g: 75,
    total_print_time_s: 36000,
    top_collections: [
      { collection_id: 1, name: "Parts", path: "parts", print_count: 8, total_cost: 20 },
    ],
    top_filaments: [
      {
        material_type: "PLA",
        material_brand: "Prusament",
        print_count: 9,
        total_g: 700,
        total_cost: 25,
      },
    ],
    top_models: [{ model_id: 1, name: "Benchy", print_count: 5, total_g: 300 }],
    top_printers: [{ printer_id: 4, name: "Voron", print_count: 12, print_time_s: 36000 }],
    cost_over_time: [{ bucket: "2026-01-01", cost: 10, filament_g: 200, print_count: 3 }],
    ...over,
  };
}

function renderStatistics(options: RenderAppOptions & { stats?: PrintStatisticsRead } = {}) {
  const { stats = statistics(), seed = [], routes = {}, ...rest } = options;
  // The statistics query is deliberately *not* seeded: the period is the whole
  // subject here, and a pre-filled cache means no request is ever made.
  return renderApp(<StatisticsPage />, {
    seed: [[queryKeys.vaultConfig, aVaultConfig()], ...seed],
    routes: {
      "GET /api/v1/models/stats/prints": json(stats),
      // Without the analytics projection the overview keeps its legacy panels.
      "GET /api/v1/analytics/metrics/": json({ status: "unavailable", reason: "disabled" }),
      "GET /api/v1/config": json(aVaultConfig()),
      ...routes,
    },
    ...rest,
  });
}

/** Choose a quick range from the Statistics time picker. */
async function pickRange(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name: /^Time range:/ }));
  const panel = await screen.findByRole("dialog", { name: "Time range" });
  await user.click(within(panel).getByRole("button", { name }));
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("StatisticsPage", () => {
  describe("prints the totals skip", () => {
    const skipped = statistics({
      total_prints: 0,
      top_models: [],
      left_out: [{ reason: "removed_printer", completed: 5, failed: 1, cancelled: 0 }],
    });
    const text = "Not counted here, printer removed: 5 completed, 1 failed, 0 cancelled.";

    it("says how many ran on a removed printer", async () => {
      renderStatistics({ stats: skipped });
      expect(await screen.findByText(text)).toBeVisible();
    });

    it("compares them in the report of the same days", async () => {
      renderStatistics({
        stats: skipped,
        at: "/statistics?range=custom&from=2026-01-21&to=2026-01-21",
      });
      await screen.findByText(text);
      const href = screen
        .getByRole("link", { name: "Compare in the cost report" })
        .getAttribute("href");
      expect(Object.fromEntries(new URL(href ?? "", "http://localhost").searchParams)).toEqual({
        tab: "costs",
        view: "reports",
        report: "prints",
        range: "custom",
        from: "2026-01-21",
        to: "2026-01-21",
      });
    });

    it("stays quiet when every print is counted", async () => {
      renderStatistics();
      await screen.findByText("Most printed Models");
      expect(screen.queryByText(/Not counted here/)).toBeNull();
    });
  });

  it("counts prints without a Model beside an empty ranking", async () => {
    renderStatistics({
      stats: statistics({ total_prints: 3, top_models: [], prints_without_model: 3 }),
    });
    expect(
      await screen.findByText("Completed prints without a Model in the library: 3"),
    ).toBeVisible();
  });

  it("leaves an unrecorded print time blank", async () => {
    renderStatistics({ stats: statistics({ total_print_time_s: 0 }) });
    expect(
      (await screen.findByText("Print time", { selector: "div" })).parentElement,
    ).toHaveTextContent(/^Print time—$/);
  });

  it("retains the chart choice after visiting Rankings", async () => {
    const user = userEvent.setup();
    renderStatistics();
    await screen.findByText("Most printed Models");
    await user.click(screen.getByRole("button", { name: "Line" }));
    await user.click(screen.getByRole("tab", { name: "Rankings" }));
    // The hidden overview stays mounted, so only one accessible heading remains.
    expect(screen.getByRole("heading", { name: "Most printed Models" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Line" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Overview" }));
    expect(screen.getByRole("button", { name: "Line" })).toHaveAttribute("aria-pressed", "true");
  });
  it("opens the signed-in user's dashboards from the Dashboards tab", async () => {
    const user = userEvent.setup();
    const { requests } = renderStatistics({
      routes: { "GET /api/v1/analytics/dashboards": json([]) },
    });

    await user.click(await screen.findByRole("tab", { name: "Dashboards" }));

    expect(await screen.findByText("No dashboards yet")).toBeVisible();
    expect(requests().some(({ url }) => url === "/api/v1/analytics/dashboards")).toBe(true);
  });
  describe("changing section", () => {
    const report = {
      "GET /api/v1/cost-reports": json({ detail: "unavailable" }, 503),
    };
    const address = () => screen.getByTestId("address").textContent;
    function Address() {
      const params = useSearchParams();
      const router = useRouter();
      return (
        <>
          <output data-testid="address">{params.toString()}</output>
          <button type="button" onClick={router.back}>
            History back
          </button>
        </>
      );
    }
    function renderAt(at: string) {
      const app = renderApp(
        <>
          <StatisticsPage />
          <Address />
        </>,
        {
          at,
          seed: [[queryKeys.vaultConfig, aVaultConfig()]],
          routes: {
            "GET /api/v1/models/stats/prints": json(statistics()),
            "GET /api/v1/analytics/metrics/": json({ status: "unavailable", reason: "disabled" }),
            "GET /api/v1/config": json(aVaultConfig()),
            ...report,
          },
        },
      );
      return { ...app, user: userEvent.setup() };
    }

    it("opens Costs on the range the overview showed", async () => {
      const { user, requests } = renderAt("/statistics?range=custom&from=2026-03-05&to=2026-03-07");

      await user.click(await screen.findByRole("tab", { name: "Costs" }));

      await waitFor(() =>
        expect(
          requests().some(({ url }) =>
            url.includes(`start=${encodeURIComponent(new Date(2026, 2, 5).toISOString())}`),
          ),
        ).toBe(true),
      );
    });

    it("shows the days of the report in the overview", async () => {
      const { user } = renderAt("/statistics?tab=costs&reportFrom=2026-03-05&through=2026-03-07");

      await user.click(await screen.findByRole("tab", { name: "Overview" }));

      expect(
        await screen.findByRole("button", {
          name: "Time range: Mar 5, 2026 – Mar 7, 2026",
        }),
      ).toBeVisible();
    });

    it("returns to the previous section with Back", async () => {
      const { user } = renderAt("/statistics?tab=costs&reportFrom=2026-03-05&through=2026-03-07");
      await user.click(await screen.findByRole("tab", { name: "Rankings" }));
      expect(address()).toBe("tab=rankings&range=custom&from=2026-03-05&to=2026-03-07");

      await user.click(screen.getByRole("button", { name: "History back" }));

      await waitFor(() =>
        expect(address()).toBe("tab=costs&reportFrom=2026-03-05&through=2026-03-07"),
      );
      expect(screen.getByRole("tab", { name: "Costs" })).toHaveAttribute("aria-selected", "true");
    });

    it("says when the overview shows other dates than an exact report", async () => {
      const exact =
        "tab=costs&view=reports&report=trends&reportStart=2026-03-05T08%3A00%3A00Z" +
        "&reportEnd=2026-03-06T08%3A00%3A00Z&reportZone=UTC&currency=EUR";
      const { user } = renderAt(`/statistics?${exact}`);

      await user.click(await screen.findByRole("tab", { name: "Overview" }));

      const note = within(await screen.findByRole("note"));
      expect(note.getByText(/Mar 5, 2026, 8:00\sAM – Mar 6, 2026, 8:00\sAM/)).toBeVisible();
      await user.click(note.getByRole("link", { name: "Back to the report" }));
      await waitFor(() => expect(address()).toContain("tab=costs"));
      expect(address()).toContain("reportStart=2026-03-05T08%3A00%3A00Z");
    });
  });

  it("reads Rankings from the statistics catalog", async () => {
    const user = userEvent.setup();
    const { requests } = renderStatistics();

    await user.click(await screen.findByRole("tab", { name: "Rankings" }));

    await waitFor(() =>
      expect(
        requests().some(({ url }) => url.startsWith("/api/v1/analytics/metrics/top_models")),
      ).toBe(true),
    );
  });
  describe("read recovery", () => {
    it.each([
      [403, false],
      [503, true],
    ] as const)("protects cached statistics during HTTP %s", async (status, retained) => {
      const app = renderStatistics();
      await screen.findByText("34.50", { exact: false });
      app.route({ "GET /api/v1/models/stats/prints": json({ detail: "unavailable" }, status) });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: queryKeys.printStats("30d") });
      });

      await screen.findByText("Failed to load statistics.");
      expect(screen.queryByText("34.50", { exact: false }) !== null).toBe(retained);
      expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
    });

    it("retries failed statistics for the selected period", async () => {
      const user = userEvent.setup();
      const app = renderStatistics({
        routes: { "GET /api/v1/models/stats/prints": json({ detail: "offline" }, 500) },
      });
      await screen.findByText("Failed to load statistics.");
      app.route({ "GET /api/v1/models/stats/prints": json(statistics()) });

      await user.click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByText("34.50", { exact: false })).toBeInTheDocument();
    });
  });

  describe("what it reports", () => {
    it("names the page", async () => {
      renderStatistics();

      expect(await screen.findByText("Statistics")).toBeInTheDocument();
    });

    it("reports the filament cost", async () => {
      renderStatistics();

      expect((await screen.findAllByText("Filament cost"))[0]).toBeInTheDocument();
    });

    it("reports the filament used", async () => {
      renderStatistics();

      expect(await screen.findByText("Filament used")).toBeInTheDocument();
    });

    it("reports a small filament use in fractions of a gram", async () => {
      renderStatistics({ stats: statistics({ total_filament_g: 0.72, avg_filament_g: 0.36 }) });

      expect((await screen.findByText("Filament used")).parentElement).toHaveTextContent("0.72 g");
      expect(screen.getByText("Avg / print").parentElement).toHaveTextContent("0.36 g");
    });

    it("lists the collections printed from most", async () => {
      renderStatistics();

      expect(await screen.findByText("Top collections")).toBeInTheDocument();
    });

    it("lists the models printed most", async () => {
      renderStatistics();

      expect(await screen.findByText("Most printed Models")).toBeInTheDocument();
    });
  });

  it("shows sub-hour printer workload without rounding it to zero", async () => {
    renderStatistics({
      stats: statistics({
        top_printers: [{ printer_id: 4, name: "Voron", print_count: 1, print_time_s: 900 }],
      }),
    });

    expect(await screen.findByText("15m 0s")).toBeVisible();
  });

  describe("the reporting period", () => {
    function lastDays(days: number) {
      const today = new Date();
      const from = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1 - days);
      return `/api/v1/models/stats/prints?from=${encodeURIComponent(from.toISOString())}`;
    }

    it("asks for thirty days by default", async () => {
      const { requests } = renderStatistics();

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes(lastDays(30)))).toBe(true),
      );
    });

    it("asks for the period the user chose", async () => {
      // The same query over 7 days and over a year produces two different
      // answers, and neither is wrong — so this is the control that matters.
      const user = userEvent.setup();
      const { requests } = renderStatistics();
      await screen.findAllByText("Filament cost");

      await pickRange(user, "Last 7 days");

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes(lastDays(7)))).toBe(true),
      );
    });

    it("ignores an obsolete period read", async () => {
      let respond!: (response: Response) => void;
      let signal: AbortSignal | null | undefined;
      const pending = new Promise<Response>((resolve) => {
        respond = resolve;
      });
      const user = userEvent.setup();
      const app = renderStatistics({
        routes: {
          [`GET ${lastDays(30)}`]: (_url, init) => {
            signal = init?.signal;
            return pending;
          },
          [`GET ${lastDays(7)}`]: json(statistics({ period: "7d", total_cost: 77 })),
        },
      });
      await waitFor(() => expect(signal).toBeDefined());

      await pickRange(user, "Last 7 days");
      expect(await screen.findByText("77.00", { exact: false })).toBeInTheDocument();
      expect(signal?.aborted).toBe(true);
      await act(async () => {
        respond(json(statistics({ total_cost: 1 })));
        await pending;
      });

      expect(screen.getByText("77.00", { exact: false })).toBeInTheDocument();
      expect(app.client.getQueryData(queryKeys.printStats("30d"))).toBeUndefined();
    });

    it("asks for a calendar month as its local-day bounds", async () => {
      const user = userEvent.setup();
      const { requests } = renderStatistics();
      await screen.findAllByText("Filament cost");

      await pickRange(user, "Last month");

      const today = new Date();
      const read = await waitFor(() => {
        const call = requests().findLast((item) => item.url.includes("stats/prints?from="));
        if (!call || call.url.includes(lastDays(30))) throw new Error("no month read yet");
        return new URL(call.url, window.location.origin).searchParams;
      });
      expect(read.has("period")).toBe(false);
      expect(read.get("from")).toBe(
        new Date(today.getFullYear(), today.getMonth() - 1, 1).toISOString(),
      );
      expect(read.get("to")).toBe(new Date(today.getFullYear(), today.getMonth(), 1).toISOString());
      expect(screen.getByRole("button", { name: /^Time range: Last month, / })).toBeVisible();
    });

    it("applies a custom range picked on the calendar", async () => {
      const user = userEvent.setup();
      const { requests } = renderStatistics();
      await screen.findAllByText("Filament cost");
      const today = new Date();
      const first = new Date(today.getFullYear(), today.getMonth() - 1, 1);
      const tenth = new Date(today.getFullYear(), today.getMonth() - 1, 10);
      const full = new Intl.DateTimeFormat("en", { dateStyle: "full" });

      await user.click(screen.getByRole("button", { name: /^Time range:/ }));
      const panel = await screen.findByRole("dialog", { name: "Time range" });
      await user.click(within(panel).getByRole("button", { name: full.format(first) }));
      expect(within(panel).getByText("Now pick the last day")).toBeVisible();
      expect(within(panel).getByRole("button", { name: "Apply" })).toBeDisabled();
      await user.click(within(panel).getByRole("button", { name: full.format(tenth) }));
      await user.click(within(panel).getByRole("button", { name: "Apply" }));

      await waitFor(() =>
        expect(
          requests().some(
            (call) =>
              call.url.includes(`from=${encodeURIComponent(first.toISOString())}`) &&
              call.url.includes(
                `to=${encodeURIComponent(new Date(today.getFullYear(), today.getMonth() - 1, 11).toISOString())}`,
              ),
          ),
        ).toBe(true),
      );
      expect(screen.getByRole("button", { name: /^Time range:/ })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
      const medium = new Intl.DateTimeFormat("en", { dateStyle: "medium" });
      expect(
        screen.getByRole("button", {
          name: `Time range: ${medium.format(first)} – ${medium.format(tenth)}`,
        }),
      ).toBeVisible();
    });

    it("asks for everything when the user picks all time", async () => {
      const user = userEvent.setup();
      const { requests } = renderStatistics();
      await screen.findAllByText("Filament cost");

      await pickRange(user, "All history");

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("period=all"))).toBe(true),
      );
    });
  });

  describe("the time-series controls", () => {
    it("plots filament usage when the filament metric is selected", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await screen.findAllByText("Filament cost");

      await user.selectOptions(screen.getByRole("combobox", { name: "Metric" }), "filament");

      expect(await screen.findByText("Filament over time")).toBeInTheDocument();
      expect(screen.getByRole("combobox", { name: "Metric" })).toHaveValue("filament");
    });

    it("plots print counts when the prints metric is selected", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await screen.findAllByText("Filament cost");

      await user.selectOptions(screen.getByRole("combobox", { name: "Metric" }), "filament");
      await user.selectOptions(screen.getByRole("combobox", { name: "Metric" }), "prints");

      expect(await screen.findByText("Completed jobs in selected period")).toBeInTheDocument();
      expect(screen.getByRole("combobox", { name: "Metric" })).toHaveValue("prints");
    });

    it("renders a line chart when the line chart type is selected", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await screen.findAllByText("Filament cost");

      await user.click(screen.getByRole("button", { name: "Line" }));

      expect(screen.getByRole("button", { name: "Line" })).toHaveAttribute("aria-pressed", "true");
    });

    it("renders a bar chart when the bar chart type is selected", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await screen.findAllByText("Filament cost");

      await user.click(screen.getByRole("button", { name: "Bar" }));

      expect(screen.getByRole("button", { name: "Bar" })).toHaveAttribute("aria-pressed", "true");
    });

    it("shows placeholders when optional statistics values are missing", async () => {
      renderStatistics({
        stats: statistics({
          start_at: null,
          total_cost: null,
          total_filament_g: null,
          cost_over_time: [{ bucket: "2026-01-01", cost: null, filament_g: null, print_count: 3 }],
        }),
      });

      expect(await screen.findByText("7-day forecast")).toBeInTheDocument();
      expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    });

    it("uses zero for a missing filament datapoint", async () => {
      const user = userEvent.setup();
      renderStatistics({
        stats: statistics({
          cost_over_time: [{ bucket: "2026-01-01", cost: 10, filament_g: null, print_count: 3 }],
        }),
      });
      await screen.findAllByText("Filament cost");

      await user.selectOptions(screen.getByRole("combobox", { name: "Metric" }), "filament");

      expect(screen.getByRole("combobox", { name: "Metric" })).toHaveValue("filament");
    });
  });

  describe("choosing which widgets to show", () => {
    it("opts into print outcomes with cancellations excluded from success rate", async () => {
      const user = userEvent.setup();
      renderStatistics({ stats: statistics({ outcomes: { failed: 4, cancelled: 8 } }) });
      await screen.findAllByText("Filament cost");
      expect(screen.queryByText("Success rate")).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Customize" }));
      await user.click(screen.getByRole("checkbox", { name: "Print outcomes" }));
      await user.keyboard("{Escape}");

      expect(await screen.findByText("75%")).toBeInTheDocument();
      expect(screen.getByText("24")).toBeInTheDocument();
      expect(JSON.parse(window.localStorage.getItem(WIDGET_PREFERENCE_KEY) ?? "[]")).toContain(
        "outcomes",
      );
    });

    it("lists the same material separately for each printer", async () => {
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, JSON.stringify(["printer-filaments"]));
      renderStatistics({
        stats: statistics({
          printer_filaments: [
            {
              printer_id: 4,
              printer_name: "North",
              material_type: "PLA",
              material_brand: null,
              print_count: 3,
              total_g: 110,
            },
            {
              printer_id: null,
              printer_name: "Workshop",
              material_type: "PLA",
              material_brand: null,
              print_count: 1,
              total_g: 42,
            },
          ],
        }),
      });

      expect(await screen.findByText("Filament by printer")).toBeInTheDocument();
      expect(screen.getAllByText("PLA")).toHaveLength(2);
      expect(screen.getByText("North").closest("tr")).toHaveTextContent("110 g");
      expect(screen.getByText("Workshop").closest("tr")).toHaveTextContent("42 g");
    });

    it("shows failures in a period without a completed print", async () => {
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, JSON.stringify(["failures"]));
      renderStatistics({
        stats: statistics({
          total_prints: 0,
          outcomes: { failed: 2, cancelled: 0 },
          printer_failures: [{ printer_id: 4, name: "North", failed: 2, completed: 0 }],
        }),
      });

      expect(await screen.findByText("No completed prints in this period.")).toBeInTheDocument();
      expect(screen.getByText("North").closest("tr")).toHaveTextContent("2");
    });

    it("shows the source breakdown for completed jobs", async () => {
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, JSON.stringify(["coverage"]));
      renderStatistics({
        stats: statistics({
          data_coverage: {
            recorded_time: 9,
            slicer_time: 2,
            recorded_filament: 5,
            slicer_filament: 3,
            known_cost: 6,
          },
        }),
      });

      expect((await screen.findByText("Recorded print time")).parentElement).toHaveTextContent(
        "9 of 12",
      );
      expect(screen.getByText("Slicer time estimate").parentElement).toHaveTextContent("2 of 12");
      expect(screen.getByText("Known filament cost").parentElement).toHaveTextContent("6 of 12");
    });

    it("names the customization dialog", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await user.click(await screen.findByRole("button", { name: "Customize" }));

      expect(
        await screen.findByRole("dialog", { name: "Visible statistics panels" }),
      ).toBeVisible();
    });

    it("focuses the first statistics checkbox when Customize opens", async () => {
      const user = userEvent.setup();
      renderStatistics();
      (await screen.findByRole("button", { name: "Customize" })).focus();
      await user.keyboard("{Enter}");

      expect(await screen.findByRole("checkbox", { name: "Most printed Models" })).toHaveFocus();
    });

    it("returns focus to Customize when dismissed with Escape", async () => {
      const user = userEvent.setup();
      renderStatistics();
      const trigger = await screen.findByRole("button", { name: "Customize" });
      trigger.focus();
      await user.keyboard("{Enter}");
      await screen.findByRole("dialog", { name: "Visible statistics panels" });
      await user.keyboard("{Escape}");

      expect(trigger).toHaveFocus();
      expect(trigger).toHaveAttribute("aria-expanded", "false");
    });

    it("remembers a widget the user hid", async () => {
      const user = userEvent.setup();
      renderStatistics();
      await user.click(await screen.findByRole("button", { name: /Customize/ }));

      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getAllByRole("checkbox")[0]);

      expect(window.localStorage.getItem(WIDGET_PREFERENCE_KEY)).not.toBeNull();
    });

    it("remembers a widget the user restored", async () => {
      const user = userEvent.setup();
      window.localStorage.setItem(
        WIDGET_PREFERENCE_KEY,
        JSON.stringify(["printers", "filaments", "collections"]),
      );
      renderStatistics();
      await user.click(await screen.findByRole("button", { name: /Customize/ }));

      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getAllByRole("checkbox")[0]);

      expect(JSON.parse(window.localStorage.getItem(WIDGET_PREFERENCE_KEY) ?? "[]")).toContain(
        "models",
      );
    });

    it("falls back to the default widgets for a preference it cannot read", async () => {
      // The value is per-browser and hand-editable; a page with nothing on it
      // reads as "you have no statistics".
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, "not json");

      renderStatistics();

      expect((await screen.findAllByText("Filament cost"))[0]).toBeInTheDocument();
    });

    it("falls back to the default widgets for a preference of the wrong shape", async () => {
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, JSON.stringify({ not: "an array" }));

      renderStatistics();

      expect((await screen.findAllByText("Filament cost"))[0]).toBeInTheDocument();
    });
  });

  describe("a period with nothing in it", () => {
    it.each([
      [
        "en",
        "Material and time totals use completed jobs. Review the selected period or manage your printers.",
        "Manage printers",
      ],
      [
        "es",
        "Los totales de material y tiempo usan los trabajos completados. Revisa el periodo seleccionado o gestiona tus impresoras.",
        "Gestionar impresoras",
      ],
    ] as const)(
      "offers a next step from empty Statistics in %s",
      async (locale, guidance, action) => {
        renderStatistics({ locale, stats: statistics({ total_prints: 0 }) });

        expect(await screen.findByText(guidance)).toBeVisible();
        expect(screen.getByRole("link", { name: action })).toHaveAttribute("href", "/printers");
      },
    );

    it("says so rather than showing a grid of zeroes", async () => {
      renderStatistics({
        stats: statistics({
          total_prints: 0,
          total_cost: null,
          total_filament_g: null,
          top_collections: [],
          top_filaments: [],
          top_models: [],
          top_printers: [],
          cost_over_time: [],
        }),
      });

      // One sentence in place of every widget: a grid of zeroes and empty charts
      // reads as a bug rather than as an honest answer.
      expect(await screen.findByText("No completed prints in this period.")).toBeInTheDocument();
    });
  });
});

describe("Statistics authoritative currency", () => {
  it("keeps nonmonetary statistics available while currency cannot be read", async () => {
    const app = renderApp(<StatisticsPage />, {
      routes: {
        "GET /api/v1/models/stats/prints": json(statistics()),
        "GET /api/v1/analytics/metrics/": json({ status: "unavailable", reason: "disabled" }),
        "GET /api/v1/config": json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Configuration could not be loaded.",
    );
    expect(screen.getByText("Filament used", { exact: true })).toBeVisible();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Metric" }), "cost");
    expect(screen.getAllByText("Cost unavailable").length).toBe(2);
    expect(screen.queryByText(/\$34\.50/)).toBeNull();
    app.route({ "GET /api/v1/config": json(aVaultConfig({ currency: "EUR" })) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(/€34\.50/)).toBeVisible();
  });
  it("does not request administrator configuration for a member", async () => {
    const app = renderApp(<StatisticsPage />, {
      auth: memberSession(),
      routes: {
        "GET /api/v1/models/stats/prints": json({ detail: "forbidden" }, 403),
        "GET /api/v1/config": json({ detail: "forbidden" }, 403),
      },
    });
    await screen.findByText("Failed to load statistics.");
    expect(
      app.requestsWithMethod("GET").filter((request) => request.url.includes("/api/v1/config")),
    ).toHaveLength(0);
  });
});

describe("Printer history in Statistics", () => {
  const endAt = "2026-01-31T00:00:00Z";
  const revision = {
    file_id: 17,
    model_name: "Bracket",
    filename: "bracket.gcode",
    version: 1,
    label: null,
  };
  const totals = { completed: 2, failed: 1, cancelled: 1, known_cost: 1, total_cost: 2 };
  const url = "/api/v1/models/stats/prints/printers/4";

  function renderHistory(at?: string) {
    return renderStatistics({
      ...(at && { at }),
      routes: {
        "GET /api/v1/printers": json([
          ...(at ? [aPrinter({ id: 3, name: "Ender" })] : []),
          aPrinter({ id: 4, name: "Test bench" }),
        ]),
        [`GET ${url}`]: json({
          totals,
          end_at: endAt,
          revisions: [{ ...totals, revision }],
          has_more: false,
        }),
        [`GET ${url}/jobs`]: (request) => {
          const secondPage =
            new URL(request, window.location.origin).searchParams.get("offset") === "20";
          return json({
            items: [
              {
                id: secondPage ? 7 : 8,
                filename: "bracket.gcode",
                state: "completed",
                revision,
                occurred_at: endAt,
                cost: secondPage ? 2 : null,
              },
            ],
            has_more: !secondPage,
          });
        },
      },
    });
  }

  async function selectPrinter(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("tab", { name: "Printer history" }));
    await user.click(await screen.findByRole("button", { name: "Printer" }));
    await user.click(screen.getByRole("option", { name: "Test bench" }));
  }

  it("shows a decided-job denominator beside frozen cost coverage", async () => {
    renderHistory();
    await selectPrinter(userEvent.setup());
    const revisions = await screen.findByRole("table", { name: "G-code revisions" });
    const row = within(revisions).getByRole("row", { name: /Bracket/ });
    expect(row).toHaveTextContent("66.7% (2 of 3)");
    expect(row).toHaveTextContent("1 of 2 completed with known cost");
    expect(row).toHaveTextContent("$2.00");
  });

  it("carries the selected reporting scope into paginated jobs", async () => {
    const user = userEvent.setup();
    const app = renderHistory();
    await pickRange(user, "Last 7 days");
    await selectPrinter(user);
    await user.click(await screen.findByRole("button", { name: "View jobs" }));

    const first = await screen.findByRole("table", { name: "Print jobs" });
    expect(within(first).getByText("Unknown")).toBeVisible();
    await user.selectOptions(screen.getByRole("combobox", { name: "Status" }), "completed");
    await user.click(await screen.findByRole("button", { name: "Next page" }));

    const second = await screen.findByRole("table", { name: "Print jobs" });
    expect(within(second).getByText("$2.00")).toBeVisible();
    const last = app
      .requests()
      .filter(({ url: target }) => target.includes(`${url}/jobs`))
      .at(-1);
    expect(last?.url).toContain(`${url}/jobs?`);
    expect(
      Object.fromEntries(new URL(last?.url ?? "", window.location.origin).searchParams),
    ).toEqual({
      from: expect.any(String),
      limit: "20",
      offset: "20",
      end_at: endAt,
      revision: "17",
      state: "completed",
    });
  });

  it("opens on the printer with the outcome named in the address", async () => {
    const app = renderHistory("/statistics?tab=printer-history&printer=4&state=failed");

    expect(await screen.findByRole("combobox", { name: "Status" })).toHaveValue("failed");
    expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent("Test bench");
    const jobs = app.requests().filter(({ url: target }) => target.includes(`${url}/jobs`));
    expect(new URL(jobs[0]?.url ?? "", window.location.origin).searchParams.get("state")).toBe(
      "failed",
    );
  });

  it("withholds a bookmarked printer history from members", async () => {
    renderStatistics({ auth: memberSession(), at: "/statistics?tab=printer-history&printer=4" });

    expect(await screen.findByRole("tab", { name: "Overview" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("keeps the printer history entry point hidden from members", async () => {
    renderStatistics({ auth: memberSession() });
    await screen.findByRole("tab", { name: "Overview" });
    expect(screen.queryByRole("tab", { name: "Printer history" })).not.toBeInTheDocument();
  });
});

describe("Production expenses", () => {
  it("opens a bookmarked lot list without an analytics projection", async () => {
    renderStatistics({
      at: "/statistics?tab=costs&view=lots",
      routes: { "GET /api/v1/cost-lots": json({ items: [], next_cursor: null }) },
    });
    expect(await screen.findByRole("tab", { name: "Production lots" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(
      await screen.findByText(/Group prints of one model or assembly/, {}, { timeout: 4000 }),
    ).toHaveTextContent(
      "calculate the cost per accepted piece. Include failed prints and retries.",
    );
  });

  it("does not fetch private lots for a member opening the same bookmark", async () => {
    const app = renderStatistics({ auth: memberSession(), at: "/statistics?tab=costs&view=lots" });
    expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
    expect(screen.queryByRole("tab", { name: "Costs" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("GET").some(({ url }) => url.includes("/cost-lots"))).toBe(false);
  });
});
