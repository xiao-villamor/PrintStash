/** A new workshop can find the inputs needed to record its first costs. */
import { expect, test, type Page } from "@playwright/test";
import { collectPageProblems, useMockApi } from "./_setup";

useMockApi();

async function serveReport(page: Page, recordCount = 0, withEnergy = false) {
  await page.route(/\/api\/v1\/cost-reports\?/, (route) => {
    const params = new URL(route.request().url()).searchParams;
    const group = (count: number, cost: string | null) => {
      const readings = { n: 0, eligible: count };
      const time = { observed_seconds: null, possible_seconds: null, attempts: readings };
      return {
        known_cost: cost,
        cost_coverage: { n: count, eligible: count },
        material_cost: cost,
        material_coverage: { n: count, eligible: count },
        counter_coverage: time,
        power_coverage: time,
        energy: {
          known_kwh: withEnergy ? "0.232" : null,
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
        unknown: group(0, null),
      },
      manufacturing: { lot_count: 0, by_category: {} },
      delivered: { shipments: 0 },
      adjustments: ledger,
      period_expenses: ledger,
      returned_units: "0",
      restocked_units: "0",
      ledger: {},
    };
    if (recordCount) {
      totals.attempts = group(recordCount, "10.000000");
    }
    return route.fulfill({
      json: {
        cut: { ...Object.fromEntries(params), as_of: new Date().toISOString() },
        totals,
        days: [{ ...totals, day: params.get("start")?.slice(0, 10) }],
        attempts: Array.from({ length: recordCount }, (_, i) => ({
          attempt_id: i + 1,
          job_id: i + 1,
          finished_at: params.get("start"),
          material_cost: null,
          missing: [],
        })),
        lots: [],
        shipments: [],
        adjustments: [],
        periods: [],
      },
    });
  });
}

test.describe("Statistics costs", () => {
  test.beforeEach(async ({ page }) => {
    await page.route(/\/api\/v1\/(cost-lots|shipments|expense-items|expense-periods)\?/, (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
  });

  test("compares the cost of fully priced prints by outcome", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await serveReport(page);
    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto("/statistics?tab=costs&view=reports&currency=USD");
    await page.getByRole("button", { name: /–.*USD/ }).click();
    const calendar = page.getByRole("dialog", { name: "Report period" });
    await calendar.getByLabel("Currency").fill("EUR");
    await calendar.getByRole("button", { name: "Apply" }).click();
    await page.getByRole("tab", { name: "Prints", exact: true }).click();
    await expect(page.getByText("€2.50", { exact: true })).toBeVisible();
    await expect(page.getByRole("row", { name: /Completed/ })).toContainText("3 (75%)");
    await expect(page.getByRole("row", { name: /Failed/ })).toContainText("€1.00");
    const completed = page.getByRole("row", { name: /Completed/ });
    await completed.scrollIntoViewIfNeeded();
    await expect(completed).toBeInViewport({ ratio: 1 });
    await page.getByRole("combobox", { name: "Outcome" }).selectOption("failed");
    await expect(page.getByText(/1 of 1 fully priced/)).toBeVisible();
    await expect(page.getByRole("link", { name: /Assign an outlet/ })).toHaveAttribute(
      "href",
      "/printers",
    );
    await page.getByRole("tab", { name: "Production lots" }).click();
    await expect(page.getByRole("tab", { name: "Production lots" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(problems).toEqual([]);
  });

  test("shows every cost destination without sliding the section bar", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await serveReport(page);
    await page.setViewportSize({ width: 412, height: 923 });
    await page.goto("/statistics?tab=costs&currency=USD");
    const list = page.getByRole("tablist", { name: "Costes" });
    await expect(list.getByRole("tab")).toHaveCount(7);
    await page.evaluate(() => document.fonts.ready);
    for (const width of [412, 320]) {
      await page.setViewportSize({ width, height: width === 412 ? 923 : 568 });
      await list.scrollIntoViewIfNeeded();
      expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      for (const name of [
        "Resumen",
        "Impresiones",
        "Tendencias",
        "Registros",
        "Gastos",
        "Envíos",
        "Lotes de fabricación",
      ]) {
        const tab = list.getByRole("tab", { name, exact: true });
        await expect(tab).toBeInViewport({ ratio: 1 });
        await tab.click();
        await expect(tab).toHaveAttribute("aria-selected", "true");
      }
    }
  });

  test("carries the report dates across phone statistics tabs", async ({ page }) => {
    await page.setViewportSize({ width: 412, height: 923 });
    await page.clock.setFixedTime(new Date(2026, 11, 17, 12));
    await serveReport(page);
    await page.goto("/statistics?tab=costs&currency=USD");
    await page.getByRole("button", { name: /–.*USD/ }).click();
    const picker = page.getByRole("dialog", { name: "Report period" });
    await picker.getByRole("button", { name: "Last month" }).click();
    await picker.getByRole("button", { name: "Apply" }).click();
    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    const range = page.getByRole("button", { name: /^Time range/ });
    await expect(range).toHaveAccessibleName(/Nov 1, 2026.*Nov 30, 2026/);
    await range.click();
    const calendar = page.getByRole("dialog", { name: "Time range" });
    await calendar.getByRole("button", { name: /November 12, 2026/ }).click();
    await calendar.getByRole("button", { name: /November 15, 2026/ }).click();
    await calendar.getByRole("button", { name: "Apply" }).click();
    await page.getByRole("tab", { name: "Costs", exact: true }).click();
    const period = page.getByRole("button", { name: /Nov 12, 2026.*Nov 15, 2026.*USD/ });
    await expect(period).toBeVisible();
    await period.click();
    await picker.getByRole("button", { name: "This month" }).click();
    await picker.getByRole("button", { name: "Apply" }).click();
    await page.reload();
    await expect(
      page.getByRole("button", { name: /Dec 1, 2026.*Dec 17, 2026.*USD/ }),
    ).toBeVisible();
    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    await expect(range).toHaveAccessibleName(/Dec 1, 2026.*Dec 17, 2026/);
  });

  test("moves to the first record on both phone pagination controls", async ({ page }) => {
    await page.setViewportSize({ width: 412, height: 804 });
    await serveReport(page, 51);
    await page.goto("/statistics?tab=costs&report=records&currency=USD");
    for (const [move, first] of [
      ["Next", 26],
      ["Previous", 1],
    ] as const) {
      const button = page.getByRole("button", { name: move, exact: true });
      await button.scrollIntoViewIfNeeded();
      await button.click();
      const row = page.getByRole("button", { name: new RegExp(`^Attempt #${first} ·`) });
      await expect(row).toBeFocused();
      await expect(row).toBeInViewport({ ratio: 1 });
    }
  });

  test("keeps the selected energy reading intact on rotation", async ({ page }) => {
    await page.setViewportSize({ width: 412, height: 923 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await serveReport(page, 0, true);
    await page.goto("/statistics?tab=costs&report=trends&currency=USD");
    const metric = page.getByRole("combobox", { name: "Indicador" });
    await metric.selectOption("failedEnergy");
    await page.getByRole("button", { name: /–.*USD/ }).click();
    await page.getByRole("button", { name: "Mes pasado", exact: true }).click();
    await page.getByRole("button", { name: "Aplicar", exact: true }).click();
    await expect(metric).toHaveValue("failedEnergy");
    const value = page.getByRole("cell", { name: /0,232.*kWh/ });
    await expect(value).toBeVisible();
    for (const viewport of [
      { width: 412, height: 923 },
      { width: 923, height: 412 },
      { width: 320, height: 568 },
    ]) {
      await page.setViewportSize(viewport);
      expect(
        await value.evaluate((el) => {
          const text = document.createRange();
          text.selectNodeContents(el);
          return new Set(Array.from(text.getClientRects(), (r) => Math.round(r.top))).size;
        }),
      ).toBe(1);
      expect(
        await value.evaluate(
          (el) =>
            el.closest("table")!.parentElement!.scrollWidth -
            el.closest("table")!.parentElement!.clientWidth,
        ),
      ).toBeLessThanOrEqual(1);
    }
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
    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto("/statistics?tab=costs&view=expenses");
    await expect(page.getByText(/Record rent, subscriptions or event fees/)).toBeVisible();
    const search = page.getByRole("searchbox", { name: "Search by reference" });
    await search.scrollIntoViewIfNeeded();
    await expect(search).toBeInViewport({ ratio: 1 });
    await page.getByRole("button", { name: "Manage templates" }).click();
    await expect(page.getByText(/Save prices you use often/)).toBeVisible();
    await page.getByRole("button", { name: "New template" }).click();
    await expect(page.getByRole("dialog")).toContainText("Where to use this template");
    expect(problems).toEqual([]);
  });
});
