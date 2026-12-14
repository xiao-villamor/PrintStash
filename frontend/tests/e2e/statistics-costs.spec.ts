/** A new workshop can find the inputs needed to record its first costs. */
import { expect, test } from "@playwright/test";
import { collectPageProblems, useMockApi } from "./_setup";

useMockApi();

test.describe("Statistics costs", () => {
  test.beforeEach(async ({ page }) => {
    await page.route(/\/api\/v1\/(cost-lots|shipments|expense-items|expense-periods)\?/, (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
  });

  test("compares the cost of fully priced prints by outcome", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.route(/\/api\/v1\/cost-reports\?/, (route) => {
      const params = new URL(route.request().url()).searchParams;
      const group = (count: number, cost: string | null) => {
        const readings = { n: 0, eligible: count };
        const time = { observed_seconds: null, possible_seconds: null, attempts: readings };
        return {
          known_cost: cost,
          cost_coverage: { n: count, eligible: count },
          counter_coverage: time,
          power_coverage: time,
          energy: {
            known_kwh: null,
            measured_kwh: null,
            estimated_kwh: null,
            manual_kwh: null,
            complete_kwh: null,
            coverage: readings,
            pending_review: 0,
            by_source: {},
          },
        };
      };
      const ledger = {
        entry_count: 0,
        technical_amount: null,
        posted_amount: null,
        unknown_entries: 0,
      };
      const totals = {
        attempts: group(4, "10.000000"),
        by_outcome: {
          completed: group(3, "9.000000"),
          failed: group(1, "1.000000"),
          cancelled: group(0, null),
        },
        manufacturing: { lot_count: 0, by_category: {} },
        delivered: { shipments: 0 },
        adjustments: ledger,
        period_expenses: ledger,
        returned_units: "0",
        restocked_units: "0",
        ledger: {},
      };
      return route.fulfill({
        json: {
          cut: { ...Object.fromEntries(params), as_of: new Date().toISOString() },
          totals,
          days: [{ ...totals, day: params.get("start")?.slice(0, 10) }],
          attempts: [],
          lots: [],
          shipments: [],
          adjustments: [],
          periods: [],
        },
      });
    });
    await page.goto("/statistics?tab=costs&view=reports");
    await page.getByLabel("Currency code").fill("EUR");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page.getByText("2.50 EUR", { exact: true })).toBeVisible();
    await expect(page.getByRole("row", { name: /Completed/ })).toContainText("3 (75%)");
    await expect(page.getByRole("row", { name: /Failed/ })).toContainText("1.00 EUR");
    await page.getByRole("combobox", { name: "Outcome" }).selectOption("failed");
    await expect(page.getByText(/1 of 1 fully priced/)).toBeVisible();
    await expect(page.getByRole("link", { name: /Assign an outlet/ })).toHaveAttribute(
      "href",
      "/printers",
    );
    await page.getByRole("link", { name: /Close a lot/ }).click();
    await expect(page.getByRole("tab", { name: "Production lots" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(problems).toEqual([]);
  });

  test("explains which pieces can ship from an empty workshop", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.goto("/statistics?tab=costs&view=lots");
    await expect(page.getByText(/Group prints of one model or assembly/)).toBeVisible();
    await page.getByRole("tab", { name: "Shipments" }).click();
    await expect(page.getByText(/Choose pieces from closed production lots/)).toBeVisible();
    await page.getByRole("button", { name: "New shipment" }).click();
    await expect(page.getByRole("dialog")).toContainText(
      "Close a production lot with accepted pieces",
    );
    expect(problems).toEqual([]);
  });

  test("distinguishes reusable costs from period expenses", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.goto("/statistics?tab=costs&view=expenses");
    await expect(page.getByText(/Save prices you use often/)).toBeVisible();
    await expect(page.getByText(/Track shared costs such as rent/)).toBeVisible();
    await page.getByRole("button", { name: "New template" }).click();
    await expect(page.getByRole("dialog")).toContainText("Where to use this template");
    expect(problems).toEqual([]);
  });
});
