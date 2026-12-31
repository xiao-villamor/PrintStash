/** Rankings read the catalog for the period, with each subject named as it is now. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CatalogRankings } from "@/components/statistics/catalog-rankings";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { StatsRange } from "@/lib/stats-range";

const METRICS = "GET /api/v1/analytics/metrics";
const NO_LABELS = { printers: {}, models: {}, collections: {} };

function report(rows: unknown[], labels: Partial<typeof NO_LABELS> = {}) {
  return json({ rows, labels: { ...NO_LABELS, ...labels } });
}

function measured(values: Record<string, number>) {
  return Object.fromEntries(Object.entries(values).map(([name, value]) => [name, { value, n: 1 }]));
}

function rankings(range: StatsRange, withoutModel: number | null = null) {
  return (
    <CatalogRankings
      range={range}
      currency="EUR"
      withoutModel={withoutModel}
      fallback={<p>Legacy rankings</p>}
    />
  );
}

function renderRankings(routes: RouteTable = {}) {
  return renderApp(rankings({ kind: "preset", preset: "30d" }), {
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
  });
}

async function rankingTable(title: string) {
  return within(await screen.findByRole("region", { name: title })).getByRole("table");
}

function firstRow(table: HTMLElement) {
  return within(table).getAllByRole("row")[1]?.textContent;
}

describe("CatalogRankings", () => {
  it("counts prints without a Model beside an empty Model ranking", async () => {
    renderApp(rankings({ kind: "preset", preset: "30d" }, 3), {
      routes: { "GET /api/v1/analytics/metrics/": report([]) },
    });

    const models = await screen.findByRole("region", { name: "Most printed Models" });
    expect(models).toHaveTextContent("Completed prints without a Model in the library: 3");
    expect(models).not.toHaveTextContent("No data for this period");
  });

  it("reads a short print time in seconds", async () => {
    renderRankings({
      [`${METRICS}/collection_totals`]: report(
        [
          {
            keys: { collection_id: 3 },
            n: 1,
            values: measured({ completed: 1, print_hours: 57 / 3600 }),
          },
        ],
        { collections: { "3": "Brackets" } },
      ),
    });

    expect(firstRow(await rankingTable("Top collections"))).toMatch(/57s/);
  });

  it("names the most printed Models", async () => {
    renderRankings();

    const table = await rankingTable("Most printed Models");
    expect(within(table).getByRole("link", { name: "Benchy" })).toHaveAttribute(
      "href",
      "/models/5",
    );
  });

  it("totals each printer with its success rate", async () => {
    renderRankings();

    const table = await rankingTable("Printer workload");
    expect(firstRow(table)).toMatch(/Voron.*3.*75%.*400 g/);
  });

  it("ranks materials by weight, with their brand", async () => {
    renderRankings();

    const table = await rankingTable("Filament usage");
    expect(firstRow(table)).toMatch(/PETG.*Sunlu.*1\.5 kg/);
  });

  it("reads small weights in grams", async () => {
    renderRankings({
      [`${METRICS}/monthly_printer_totals`]: report(
        [
          {
            keys: { printer_id: 1, bucket: "2026-11-01" },
            n: 1,
            values: measured({ completed: 1, failed: 0, filament_g: 0.72 }),
          },
        ],
        { printers: { "1": "Voron" } },
      ),
      [`${METRICS}/material_consumption`]: report([
        {
          keys: { material_type: "PETG", material_brand: "Sunlu" },
          n: 1,
          values: measured({ filament_kg: 0.0014316 }),
        },
      ]),
    });

    expect(firstRow(await rankingTable("Printer workload"))).toMatch(/Voron.*0\.72 g/);
    expect(firstRow(await rankingTable("Filament usage"))).toMatch(/PETG.*1\.43 g/);
  });

  it("names collections with their print totals", async () => {
    renderRankings();

    const table = await rankingTable("Top collections");
    expect(firstRow(table)).toMatch(/Brackets.*5.*12 h.*9\.00/);
  });

  it("shows an unknown cost or print time as unknown, never zero", async () => {
    renderRankings({
      [`${METRICS}/collection_totals`]: report(
        [
          {
            keys: { collection_id: 3 },
            n: 5,
            values: {
              completed: { value: 5, n: 5 },
              print_hours: { value: null, n: 0 },
              total_cost: { value: null, n: 0 },
            },
          },
        ],
        { collections: { "3": "Brackets" } },
      ),
    });

    const row = firstRow(await rankingTable("Top collections")) ?? "";
    expect(row).toMatch(/Brackets/);
    expect(row).not.toMatch(/0\.00|0 h/);
    expect(row).toMatch(/—.*—/);
  });

  it("ranks prints outside any collection last, under their own name", async () => {
    renderRankings({
      [`${METRICS}/collection_totals`]: report(
        [
          { keys: { collection_id: null }, n: 9, values: measured({ completed: 9 }) },
          { keys: { collection_id: 3 }, n: 2, values: measured({ completed: 2 }) },
        ],
        { collections: { "3": "Brackets" } },
      ),
    });

    const table = await rankingTable("Top collections");
    const names = within(table)
      .getAllByRole("rowheader")
      .map((header) => header.textContent);
    expect(names).toEqual(["Brackets", "Not in a collection"]);
    expect(table).not.toHaveTextContent("Removed collection");
  });

  it("says a material was not recorded rather than naming it Unknown", async () => {
    renderRankings({
      [`${METRICS}/material_consumption`]: report([
        {
          keys: { material_type: null, material_brand: null },
          n: 4,
          values: measured({ filament_kg: 3 }),
        },
        {
          keys: { material_type: "PLA", material_brand: null },
          n: 1,
          values: measured({ filament_kg: 1 }),
        },
      ]),
    });

    const table = await rankingTable("Filament usage");
    const names = within(table)
      .getAllByRole("rowheader")
      .map((header) => header.textContent);
    expect(names).toEqual(["PLA", "Material not recorded"]);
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

  it("reads only the leading rows of the library rankings", async () => {
    const { requests } = renderRankings();
    await rankingTable("Most printed Models");

    const limits = Object.fromEntries(
      requests().map(({ url }) => {
        const { pathname, searchParams } = new URL(url, window.location.origin);
        return [pathname.split("/").at(-1), searchParams.get("limit")];
      }),
    );
    expect(limits).toEqual({
      top_models: "50",
      collection_totals: "50",
      monthly_printer_totals: null,
      material_consumption: null,
    });
  });
});

const NAMES = Object.fromEntries(
  Array.from({ length: 100 }, (_, index) => [String(index + 1), `Folder ${index + 1}`]),
);

function firstCollections(ids: number[], groups = 25_000) {
  return json({
    rows: ids.map((id, index) => ({
      keys: { collection_id: id },
      n: 1,
      values: measured({ completed: 60 - index, print_hours: 1, total_cost: id }),
    })),
    labels: { ...NO_LABELS, collections: NAMES },
    ranking: { groups, total: 600, largest: 120 },
  });
}

const LEADERS = Array.from({ length: 50 }, (_, index) => index + 1);

function collectionRoutes(reordered: (query: URLSearchParams) => Response): RouteTable {
  return {
    [`${METRICS}/collection_totals`]: (url: string) => {
      const query = new URL(url, window.location.origin).searchParams;
      const leading = !query.has("sort_by") && query.get("direction") === "desc";
      return leading ? firstCollections(LEADERS) : reordered(query);
    },
  };
}

async function collectionNames() {
  return within(await rankingTable("Top collections"))
    .getAllByRole("rowheader")
    .map((header) => header.textContent);
}

async function sortCollections(column: string) {
  const user = userEvent.setup();
  const table = await rankingTable("Top collections");
  await user.click(within(table).getByRole("button", { name: column }));
}

function collectionReads(requests: () => { url: string }[]) {
  return requests().filter(({ url }) => url.includes("collection_totals"));
}

describe("A ranking larger than the rows it reads", () => {
  it("measures shares against the whole library", async () => {
    renderRankings(collectionRoutes(() => firstCollections([])));

    const table = await rankingTable("Top collections");
    expect(screen.getByText("Top 8 of 25000 by Prints")).toBeVisible();
    expect(firstRow(table)).toMatch(/Folder 1.*60.*10%/);
  });

  it("asks the server for the rows that lead another column", async () => {
    const orders: string[] = [];
    renderRankings(
      collectionRoutes((query) => {
        orders.push(`${query.get("sort_by")} ${query.get("direction")}`);
        return firstCollections([90, 80, 70]);
      }),
    );

    await sortCollections("Filament cost");

    await waitFor(async () =>
      expect(await collectionNames()).toEqual(["Folder 90", "Folder 80", "Folder 70"]),
    );
    expect(orders).toEqual(["total_cost desc"]);
    expect(screen.getByText("Top 8 of 25000 by Filament cost")).toBeVisible();
    expect(screen.getByRole("columnheader", { name: "Filament cost" })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
  });

  it("asks for the smallest first when the ranked column is reversed", async () => {
    const orders: (string | null)[] = [];
    renderRankings(
      collectionRoutes((query) => {
        orders.push(query.get("sort_by"), query.get("direction"));
        return firstCollections([99]);
      }),
    );

    await sortCollections("Prints");

    await waitFor(async () => expect(await collectionNames()).toEqual(["Folder 99"]));
    expect(orders).toEqual([null, "asc"]);
  });

  it("keeps the rows on screen while another order loads", async () => {
    const answer = Promise.withResolvers<Response>();
    renderRankings({
      [`${METRICS}/collection_totals`]: (url: string) =>
        url.includes("sort_by") ? answer.promise : firstCollections(LEADERS),
    });

    await sortCollections("Filament cost");

    expect((await collectionNames())[0]).toBe("Folder 1");
    answer.resolve(firstCollections([90]));
    await waitFor(async () => expect(await collectionNames()).toEqual(["Folder 90"]));
  });

  it("keeps the ranking when another order fails, until a retry reads it", async () => {
    let failing = true;
    const user = userEvent.setup();
    renderRankings(
      collectionRoutes(() =>
        failing ? json({ detail: "boom" }, 500) : firstCollections([90, 80]),
      ),
    );

    await sortCollections("Filament cost");

    const retry = await screen.findByRole("button", { name: "Retry" });
    expect((await collectionNames())[0]).toBe("Folder 1");
    expect(screen.getByText("Top 8 of 25000 by Prints")).toBeVisible();
    failing = false;
    await user.click(retry);
    await waitFor(async () => expect(await collectionNames()).toEqual(["Folder 90", "Folder 80"]));
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("keeps the chosen order when the period changes", async () => {
    const periods = new Set<string | null>();
    const { rerender } = renderRankings(
      collectionRoutes((query) => {
        periods.add(query.get("from"));
        return firstCollections(periods.size === 1 ? [90] : [77]);
      }),
    );
    await sortCollections("Filament cost");
    await waitFor(async () => expect(await collectionNames()).toEqual(["Folder 90"]));

    rerender(rankings({ kind: "preset", preset: "90d" }));

    await waitFor(async () => expect(await collectionNames()).toEqual(["Folder 77"]));
    expect(screen.getByText("Top 8 of 25000 by Filament cost")).toBeVisible();
  });
});

describe("A ranking read whole", () => {
  it("sorts by another column without reading again", async () => {
    const { requests } = renderRankings({
      [`${METRICS}/collection_totals`]: firstCollections([4, 9, 2], 3),
    });

    await sortCollections("Filament cost");

    expect(await collectionNames()).toEqual(["Folder 9", "Folder 4", "Folder 2"]);
    expect(collectionReads(requests)).toHaveLength(1);
  });
});
