/** Rankings read the catalog for the period, with each subject named as it is now. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CatalogRankings } from "@/components/statistics/catalog-rankings";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const METRICS = "GET /api/v1/analytics/metrics";
const NO_LABELS = { printers: {}, models: {}, collections: {} };

function report(rows: unknown[], labels: Partial<typeof NO_LABELS> = {}) {
  return json({ rows, labels: { ...NO_LABELS, ...labels } });
}

function measured(values: Record<string, number>) {
  return Object.fromEntries(Object.entries(values).map(([name, value]) => [name, { value, n: 1 }]));
}

function renderRankings(routes: RouteTable = {}) {
  return renderApp(
    <CatalogRankings period="30d" currency="EUR" fallback={<p>Legacy rankings</p>} />,
    {
      routes: {
        [`${METRICS}/top_models`]: report(
          [{ keys: { model_id: 5 }, n: 1, values: measured({ completed: 58 }) }],
          { models: { "5": "Benchy" } },
        ),
        [`${METRICS}/monthly_printer_totals`]: report(
          [
            {
              keys: { printer_id: 1, bucket: "2026-11-01" },
              n: 4,
              values: measured({ completed: 3, failed: 1, filament_g: 400 }),
            },
          ],
          { printers: { "1": "Voron" } },
        ),
        [`${METRICS}/material_consumption`]: report([
          {
            keys: { material_type: "PETG", material_brand: "Sunlu" },
            n: 2,
            values: measured({ filament_kg: 1.5 }),
          },
        ]),
        [`${METRICS}/collection_totals`]: report(
          [
            {
              keys: { collection_id: 3 },
              n: 5,
              values: measured({ completed: 5, print_hours: 12, total_cost: 9 }),
            },
          ],
          { collections: { "3": "Brackets" } },
        ),
        ...routes,
      },
    },
  );
}

async function rankingTable(title: string) {
  return within(await screen.findByRole("region", { name: title })).getByRole("table");
}

function firstRow(table: HTMLElement) {
  return within(table).getAllByRole("row")[1]?.textContent;
}

describe("CatalogRankings", () => {
  it("names the most printed Models", async () => {
    renderRankings();

    const table = await rankingTable("Most printed models");
    expect(within(table).getByRole("link", { name: "Benchy" })).toHaveAttribute(
      "href",
      "/models/5",
    );
  });

  it("totals each printer with its success rate", async () => {
    renderRankings();

    const table = await rankingTable("Printer workload");
    expect(firstRow(table)).toMatch(/Voron.*3.*75%.*0\.4 kg/);
  });

  it("ranks materials by weight, with their brand", async () => {
    renderRankings();

    const table = await rankingTable("Filament usage");
    expect(firstRow(table)).toMatch(/PETG.*Sunlu.*1\.5 kg/);
  });

  it("names collections with their print totals", async () => {
    renderRankings();

    const table = await rankingTable("Top collections");
    expect(firstRow(table)).toMatch(/Brackets.*5.*12 h.*9\.00/);
  });

  it("shows the legacy rankings without print analytics", async () => {
    renderRankings({
      [`${METRICS}/top_models`]: json({ status: "unavailable", reason: "disabled" }),
    });

    expect(await screen.findByText("Legacy rankings")).toBeVisible();
  });

  it("offers a retry when a read fails", async () => {
    renderRankings({ [`${METRICS}/collection_totals`]: json({ detail: "boom" }, 500) });

    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
  });
});
