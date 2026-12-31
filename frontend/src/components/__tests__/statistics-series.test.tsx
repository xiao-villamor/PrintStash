/** Shared statistics ranges keep all measures on the same calendar and filters. */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StatisticsSeries } from "@/components/statistics-series";
import type { MetricReportRow } from "@/lib/api/analytics";
import type { StatsRange } from "@/lib/stats-range";
import type { PrintStatisticsRead } from "@/types";
import { aCollectionNode, aPrinter } from "@/test-support/factories";
import { givePlotsRoom } from "@/test-support/plots";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { json, renderApp } from "@/test-support/render";
import { reading } from "@/test-support/readings";

const LAST_30: StatsRange = { kind: "preset", preset: "30d" };

const prefix = "/api/v1/analytics/metrics/";

function metricQueries(requests: () => { url: string }[]) {
  return requests()
    .filter(({ url }) => url.startsWith(prefix) && url.includes("/series"))
    .map(({ url }) => new URL(url, "http://localhost").searchParams);
}

function statistics(): PrintStatisticsRead {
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
      { collection_id: null, name: "Unfiled", path: null, print_count: 4, total_cost: null },
    ],
    top_filaments: [
      {
        material_type: "PLA",
        material_brand: "Prusament",
        print_count: 9,
        total_g: 700,
        total_cost: 25,
      },
      {
        material_type: "PLA",
        material_brand: "Bambu",
        print_count: 2,
        total_g: 100,
        total_cost: 3,
      },
      {
        material_type: null,
        material_brand: null,
        print_count: 1,
        total_g: null,
        total_cost: null,
      },
    ],
    top_models: [],
    top_printers: [
      { printer_id: 4, name: "Voron", print_count: 12, print_time_s: 36000 },
      { printer_id: null, name: "Removed printer", print_count: 1, print_time_s: 60 },
    ],
    cost_over_time: [],
  };
}

describe("StatisticsSeries", () => {
  it("applies the shared calendar filters to every business metric", async () => {
    const { requests } = renderApp(
      <StatisticsSeries range={{ kind: "preset", preset: "7d" }} stats={undefined} />,
      {
        at: "/statistics?tab=series&range=7d&step=week&printer=2&collection=3&material=PLA",
        routes: { [`GET ${prefix}`]: json({ rows: [] }) },
      },
    );

    await waitFor(() => {
      const queries = metricQueries(requests);
      expect(queries).toHaveLength(4);
      for (const query of queries) {
        expect(query.get("step")).toBe("week");
        expect(query.get("printer_id")).toBe("2");
        expect(query.get("collection_id")).toBe("3");
        expect(query.get("material_type")).toBe("PLA");
      }
    });
  });

  it("sums each measure over the whole range", async () => {
    renderApp(<StatisticsSeries range={LAST_30} stats={undefined} currency="EUR" />, {
      at: "/statistics?tab=series",
      routes: {
        [`GET ${prefix}print_outcomes/`]: json({
          rows: [
            {
              keys: { bucket: "2026-03-01" },
              n: 3,
              values: {
                completed: { value: 2, n: 2 },
                failed: { value: 1, n: 1 },
                cancelled: { value: null, n: 0 },
              },
            },
            {
              keys: { bucket: "2026-03-02" },
              n: 4,
              values: {
                completed: { value: 4, n: 4 },
                failed: { value: 0, n: 0 },
                cancelled: { value: 1, n: 1 },
              },
            },
          ],
        }),
        [`GET ${prefix}success_rate/`]: json({ rows: [] }),
        [`GET ${prefix}print_cost/`]: json({
          rows: [
            { keys: { bucket: "2026-03-01" }, n: 7, values: { total_cost: { value: 12.5, n: 7 } } },
            { keys: { bucket: "2026-03-02" }, n: 2, values: { total_cost: { value: 1, n: 2 } } },
          ],
        }),
        [`GET ${prefix}print_filament_kg/`]: json({
          rows: [{ keys: { bucket: "2026-03-01" }, n: 0, values: {} }],
        }),
      },
    });

    const panel = async (title: string) =>
      within(await screen.findByRole("region", { name: title }));
    const outcomes = await panel("Print outcomes");
    expect(outcomes.getByText("Completed").closest("li")).toHaveTextContent("6");
    expect(outcomes.getByText("Failed").closest("li")).toHaveTextContent("1");
    expect(outcomes.getByText("Cancelled").closest("li")).toHaveTextContent("1");
    // Six of the seven decided prints finished.
    expect((await panel("Success rate")).getByText(reading("86%"))).toBeVisible();
    expect((await panel("Filament cost")).getByText("€13.50")).toBeVisible();
    // No bucket recorded any filament, so the total is unknown rather than zero.
    expect((await panel("Filament")).getByText("—")).toBeVisible();
  });

  it("says when the series are unavailable", async () => {
    renderApp(<StatisticsSeries range={LAST_30} stats={undefined} />, {
      at: "/statistics?tab=series",
      routes: { [`GET ${prefix}`]: json({ status: "unavailable", reason: "rebuilding" }) },
    });

    expect(await screen.findByText("Analytics series are unavailable.")).toBeVisible();
  });

  it("offers the filter choices recorded in the range, each searchable by name", async () => {
    const user = userEvent.setup();
    const { requests } = renderApp(<StatisticsSeries range={LAST_30} stats={statistics()} />, {
      at: "/statistics?tab=series&collection=1",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });
    async function options(name: string) {
      await user.click(screen.getByRole("button", { name }));
      const dialog = await screen.findByRole("dialog", { name });
      return within(dialog);
    }

    expect(screen.getByRole("button", { name: "Collection" })).toHaveTextContent("Parts");
    const printers = await options("Printer");
    expect(printers.getAllByRole("option").map((item) => item.textContent)).toEqual([
      "All printers",
      "Voron",
    ]);
    await user.type(printers.getByRole("combobox", { name: "Search" }), "vor");
    await user.click(printers.getByRole("option", { name: "Voron" }));
    await waitFor(() => expect(metricQueries(requests).at(-1)?.get("printer_id")).toBe("4"));
    expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent("Voron");

    const materials = await options("Material");
    expect(materials.getAllByRole("option").map((item) => item.textContent)).toEqual([
      "All materials",
      "PLA",
    ]);
    await user.keyboard("{Escape}");
    const collections = await options("Collection");
    await user.click(collections.getByRole("option", { name: "All collections" }));

    await waitFor(() => expect(metricQueries(requests).at(-1)?.has("collection_id")).toBe(false));
    expect(metricQueries(requests).at(-1)?.get("printer_id")).toBe("4");
  });

  it("offers what printed in the range beyond the ten busiest", async () => {
    const user = userEvent.setup();
    const labels = { printers: { "11": "Anycubic" }, models: {}, collections: { "12": "Spares" } };
    const report = (keys: MetricReportRow["keys"]) =>
      json({ rows: [{ keys, n: 1, values: {} }], labels });
    const { requests } = renderApp(<StatisticsSeries range={LAST_30} stats={statistics()} />, {
      at: "/statistics?tab=series",
      routes: {
        [`GET ${prefix}`]: json({ rows: [] }),
        [`GET ${prefix}monthly_printer_totals`]: report({ printer_id: 11 }),
        [`GET ${prefix}material_consumption`]: report({ material_type: "ASA" }),
        [`GET ${prefix}collection_totals`]: report({ collection_id: 12 }),
      },
    });

    for (const [picker, name] of [
      ["Material", "ASA"],
      ["Collection", "Spares"],
      ["Printer", "Anycubic"],
    ] as const) {
      await user.click(screen.getByRole("button", { name: picker }));
      const dialog = within(await screen.findByRole("dialog", { name: picker }));
      await user.click(await dialog.findByRole("option", { name }));
    }

    await waitFor(() => expect(metricQueries(requests).at(-1)?.get("printer_id")).toBe("11"));
    expect(metricQueries(requests).at(-1)?.get("material_type")).toBe("ASA");
    expect(metricQueries(requests).at(-1)?.get("collection_id")).toBe("12");
  });

  it("offers a printer that starts printing outside the ten busiest", async () => {
    const user = userEvent.setup();
    const socket: EventSocket = {
      onopen: null,
      onclose: null,
      onmessage: null,
      send() {},
      close() {},
    };
    setEventSocketFactory(async () => socket);
    let active = false;
    renderApp(<StatisticsSeries range={LAST_30} stats={statistics()} />, {
      at: "/statistics?tab=series",
      routes: {
        [`GET ${prefix}`]: json({ rows: [] }),
        [`GET ${prefix}monthly_printer_totals`]: () =>
          json({
            rows: active ? [{ keys: { printer_id: 11 }, n: 1, values: {} }] : [],
            labels: { printers: { "11": "Anycubic" }, models: {}, collections: {} },
          }),
      },
    });
    await user.click(screen.getByRole("button", { name: "Printer" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Printer" }));
    expect(dialog.queryByRole("option", { name: "Anycubic" })).toBeNull();

    active = true;
    act(() => socket.onmessage?.({ data: '{"type":"analytics_changed"}' }));

    expect(
      await dialog.findByRole("option", { name: "Anycubic" }, { timeout: 4000 }),
    ).toBeVisible();
  }, 10_000);

  it("totals a small filament use in grams", async () => {
    const row = (bucket: string, kilograms: number) => ({
      keys: { bucket },
      n: 1,
      values: { filament_kg: { value: kilograms, n: 1 } },
    });
    renderApp(<StatisticsSeries range={LAST_30} stats={undefined} />, {
      at: "/statistics?tab=series",
      routes: {
        [`GET ${prefix}`]: json({ rows: [] }),
        [`GET ${prefix}print_filament_kg/`]: json({
          rows: [row("2026-03-01", 0.00072), row("2026-03-02", 0.0014316)],
        }),
      },
    });

    const panel = within(await screen.findByRole("region", { name: "Filament" }));
    expect(panel.getByText(reading("2.15 g"))).toBeVisible();
  });

  it("names a chosen filter that printed nothing in the range", async () => {
    renderApp(<StatisticsSeries range={LAST_30} stats={statistics()} />, {
      at: "/statistics?tab=series&printer=9&collection=7&material=PETG",
      routes: {
        [`GET ${prefix}`]: json({ rows: [] }),
        "GET /api/v1/printers": json([aPrinter({ id: 9, name: "Prusa MK4" })]),
        "GET /api/v1/collections/lookup?id=7": json({
          collection: aCollectionNode({ id: 7, name: "Spares" }),
          ancestors: [],
        }),
      },
    });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent("Prusa MK4"),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Collection" })).toHaveTextContent("Spares"),
    );
    expect(screen.getByRole("button", { name: "Material" })).toHaveTextContent("PETG");
  });

  it("changes the step from its segments", async () => {
    const user = userEvent.setup();
    const { requests } = renderApp(<StatisticsSeries range={LAST_30} stats={undefined} />, {
      at: "/statistics?tab=series",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });
    const step = screen.getByRole("radiogroup", { name: "Step" });
    expect(within(step).getByRole("radio", { name: "Day" })).toBeChecked();

    await user.click(within(step).getByRole("radio", { name: "Week" }));

    await waitFor(() => expect(metricQueries(requests).at(-1)?.get("step")).toBe("week"));
    expect(within(step).getByRole("radio", { name: "Week" })).toBeChecked();
  });

  it("reads all history by month", async () => {
    const { requests } = renderApp(
      <StatisticsSeries range={{ kind: "preset", preset: "all" }} stats={undefined} />,
      {
        at: "/statistics?tab=series&range=all",
        routes: { [`GET ${prefix}`]: json({ rows: [] }) },
      },
    );

    await waitFor(() => expect(metricQueries(requests)).toHaveLength(4));
    for (const query of metricQueries(requests)) {
      expect(query.get("step")).toBe("month");
      expect(query.has("from")).toBe(false);
    }
  });

  it("reads a custom range over its whole local days", async () => {
    const { requests } = renderApp(
      <StatisticsSeries
        range={{ kind: "custom", start: "2026-03-05", through: "2026-03-07" }}
        stats={undefined}
      />,
      {
        at: "/statistics?tab=series&range=custom&from=2026-03-05&to=2026-03-07",
        routes: { [`GET ${prefix}`]: json({ rows: [] }) },
      },
    );

    await waitFor(() => expect(metricQueries(requests)).toHaveLength(4));
    const [query] = metricQueries(requests);
    expect(query.get("step")).toBe("day");
    expect(query.get("from")).toBe(new Date("2026-03-05T00:00:00").toISOString());
    expect(query.get("to")).toBe(new Date("2026-03-08T00:00:00").toISOString());
  });

  it("reads a long custom range by month unless a step is chosen", async () => {
    const { requests } = renderApp(
      <StatisticsSeries
        range={{ kind: "custom", start: "2026-01-01", through: "2026-06-30" }}
        stats={undefined}
      />,
      {
        at: "/statistics?tab=series&range=custom&from=2026-01-01&to=2026-06-30",
        routes: { [`GET ${prefix}`]: json({ rows: [] }) },
      },
    );

    await waitFor(() => expect(metricQueries(requests)).toHaveLength(4));
    for (const query of metricQueries(requests)) expect(query.get("step")).toBe("month");
  });

  describe("a range that ends on a day without prints", () => {
    const range: StatsRange = { kind: "custom", start: "2026-03-05", through: "2026-03-07" };
    const recorded = (name: string, amount: number) =>
      json({
        rows: [
          { keys: { bucket: "2026-03-05" }, n: 1, values: { [name]: { value: amount, n: 1 } } },
        ],
      });

    beforeEach(givePlotsRoom);
    afterEach(() => vi.restoreAllMocks());

    it.each([
      ["Filament", "Filament0 kg"],
      ["Filament cost", "Filament cost—"],
      ["Success rate", "Success rate—"],
    ])("reads its last day in %s as %s", async (name, reading) => {
      const user = userEvent.setup();
      renderApp(<StatisticsSeries range={range} stats={undefined} currency="EUR" />, {
        at: "/statistics?tab=series",
        routes: {
          [`GET ${prefix}print_outcomes/`]: recorded("completed", 1),
          [`GET ${prefix}success_rate/`]: recorded("success_rate", 100),
          [`GET ${prefix}print_cost/`]: recorded("total_cost", 4),
          [`GET ${prefix}print_filament_kg/`]: recorded("filament_kg", 2),
        },
      });

      (await screen.findByRole("application", { name })).focus();
      await user.keyboard("{ArrowLeft}");

      expect(screen.getByText("Sat, Mar 7, 2026").parentElement).toHaveTextContent(reading);
    });
  });
});
