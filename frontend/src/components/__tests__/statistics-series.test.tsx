/** Shared statistics ranges keep all measures on the same calendar and filters. */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { StatisticsSeries } from "@/components/statistics-series";
import type { PrintStatisticsRead } from "@/types";
import { json, renderApp } from "@/test-support/render";
import { reading } from "@/test-support/readings";

const prefix = "/api/v1/analytics/metrics/";

function metricQueries(requests: () => { url: string }[]) {
  return requests()
    .filter(({ url }) => url.startsWith(prefix))
    .map(({ url }) => new URL(url, "http://localhost").searchParams);
}

function statistics(): PrintStatisticsRead {
  return {
    period: "30d",
    start_at: "2026-01-01T00:00:00Z",
    end_at: "2026-01-31T00:00:00Z",
    total_prints: 12,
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
    const { requests } = renderApp(<StatisticsSeries stats={undefined} />, {
      at: "/statistics?tab=series&range=7d&step=week&printer=2&collection=3&material=PLA",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });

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
    renderApp(<StatisticsSeries stats={undefined} currency="EUR" />, {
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
    expect((await panel("Cost")).getByText("€13.50")).toBeVisible();
    // No bucket recorded any filament, so the total is unknown rather than zero.
    expect((await panel("Filament")).getByText("—")).toBeVisible();
  });

  it("says when the series are unavailable", async () => {
    renderApp(<StatisticsSeries stats={undefined} />, {
      at: "/statistics?tab=series",
      routes: { [`GET ${prefix}`]: json({ status: "unavailable", reason: "rebuilding" }) },
    });

    expect(await screen.findByText("Analytics series are unavailable.")).toBeVisible();
  });

  it("offers the filter choices recorded in the period", async () => {
    const { requests } = renderApp(<StatisticsSeries stats={statistics()} />, {
      at: "/statistics?tab=series&collection=1",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });
    const options = (name: string) =>
      within(screen.getByRole("combobox", { name }))
        .getAllByRole("option")
        .map((item) => item.textContent);

    expect(options("Printer")).toEqual(["All", "Voron"]);
    expect(options("Material")).toEqual(["All", "PLA"]);
    expect(options("Collection")).toEqual(["All", "Parts"]);

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "4");
    await waitFor(() => expect(metricQueries(requests).at(-1)?.get("printer_id")).toBe("4"));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Collection" }), "");

    await waitFor(() => expect(metricQueries(requests).at(-1)?.has("collection_id")).toBe(false));
    expect(metricQueries(requests).at(-1)?.get("printer_id")).toBe("4");
  });

  it("reads all history by month", async () => {
    const { requests } = renderApp(<StatisticsSeries stats={undefined} />, {
      at: "/statistics?tab=series&range=all",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });

    await waitFor(() => expect(metricQueries(requests)).toHaveLength(4));
    for (const query of metricQueries(requests)) {
      expect(query.get("step")).toBe("month");
      expect(query.has("from")).toBe(false);
    }
  });

  it("waits for a custom range that ends after it starts", async () => {
    const { requests } = renderApp(<StatisticsSeries stats={undefined} />, {
      at: "/statistics?tab=series&range=custom&from=2026-03-05&to=2026-03-01",
      routes: { [`GET ${prefix}`]: json({ rows: [] }) },
    });
    expect(screen.getByLabelText("Start date")).toHaveValue("2026-03-05");
    expect(metricQueries(requests)).toEqual([]);

    fireEvent.change(screen.getByLabelText("End date"), { target: { value: "2026-03-07" } });

    await waitFor(() => expect(metricQueries(requests)).toHaveLength(4));
    const [query] = metricQueries(requests);
    expect(query.get("from")).toBe(new Date("2026-03-05T00:00:00").toISOString());
    expect(query.get("to")).toBe(new Date("2026-03-08T00:00:00").toISOString());
  });
});
