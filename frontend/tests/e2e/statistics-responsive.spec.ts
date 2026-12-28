/** Statistics keeps filters, rankings and report details reachable on small screens. */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";
import { PIXEL_9 } from "../playwright-mobile";

useMockApi();

test.use({ viewport: { width: 320, height: 568 } });

test.describe("Pixel 9", () => {
  test.use(PIXEL_9);

  test("fits the chart filters into the phone panel", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/statistics");
    const panel = page.getByRole("region", { name: "Resumen del periodo", exact: true });
    await panel.getByRole("button", { name: "Editar Resumen del periodo" }).tap();
    const filters = panel.getByRole("button", { name: /^(Mostrar|Impresora|Colección|Material):/ });
    await expect(filters).toHaveCount(4);
    for (const [width, rows] of [
      [412, 2],
      [320, 4],
    ] as const) {
      await page.setViewportSize({ width, height: 923 });
      await expect
        .poll(() =>
          filters.evaluateAll((items) => {
            const bounds = items.map((b) => b.getBoundingClientRect());
            return [
              new Set(bounds.map((b) => b.top)).size,
              new Set(bounds.map((b) => b.width)).size,
              items.every((b, i) => bounds[i].height >= 44 && b.scrollWidth <= b.clientWidth),
            ];
          }),
        )
        .toEqual([rows, 1, true]);
    }
    await filters.last().tap();
    await page.keyboard.press("Escape");
    await expect(filters.last()).toBeFocused();
    await panel.getByRole("button", { name: "Listo" }).tap();
    await expect(filters).toHaveCount(0);
  });

  test("moves a summary panel using touch controls", async ({ page }) => {
    await page.goto("/statistics");
    const summary = page.getByRole("region", { name: "Period summary", exact: true });
    const actions = summary.getByRole("button", { name: "Actions for Period summary" });
    const edit = summary.getByRole("button", { name: "Edit Period summary" });
    await expect(edit).toBeInViewport({ ratio: 1 });
    await expect(summary.getByRole("button", { name: "Drag Period summary" })).toBeHidden();
    for (const control of [actions, edit, page.getByRole("button", { name: "Add panels" })]) {
      const bounds = await control.boundingBox();
      expect(bounds!.height).toBeGreaterThanOrEqual(44);
      expect(bounds!.width).toBeGreaterThanOrEqual(44);
    }
    await edit.tap();
    const done = summary.getByRole("button", { name: "Done" });
    await expect(done).toBeInViewport({ ratio: 1 });
    await done.tap();
    await actions.tap();
    const later = page.getByRole("menuitem", { name: "Move later" });
    await expect(later).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("menu")).toHaveCSS("scale", "none");
    expect((await later.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    const save = page.waitForResponse(
      (response) =>
        response.url().endsWith("/dashboards/overview") && response.request().method() === "PUT",
    );
    await later.tap();
    expect((await save).ok()).toBe(true);
    await expect(actions).toBeInViewport({ ratio: 1 });
    await page.reload();
    const panels = page.getByRole("list", { name: "Overview" }).getByRole("listitem");
    await expect(panels.nth(1).getByRole("heading", { name: "Period summary" })).toBeVisible();
  });

  for (const [path, name, triggerName] of [
    ["/statistics", "Time range", /^Time range:/],
    ["/statistics?tab=costs&view=reports&currency=USD", "Report period", /–.*USD/],
  ] as const) {
    test(`keeps ${name} shortcuts easy to tap`, async ({ page }) => {
      await page.goto(path);
      const trigger = page.getByRole("button", { name: triggerName });
      await expect(trigger).toBeInViewport({ ratio: 1 });
      expect((await trigger.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await trigger.tap();
      const dialog = page.getByRole("dialog", { name });
      const presets = dialog.getByRole("listitem").getByRole("button");
      await expect(dialog).toHaveCSS("scale", "none");
      await expect(presets.first()).toBeInViewport({ ratio: 1 });
      await expect(presets.last()).toBeInViewport({ ratio: 1 });
      expect(
        await presets.evaluateAll((items) =>
          items.every((b) => b.getBoundingClientRect().height >= 44),
        ),
      ).toBe(true);
      const apply = dialog.getByRole("button", { name: "Apply" });
      await apply.scrollIntoViewIfNeeded();
      await expect(apply).toBeInViewport({ ratio: 1 });
      expect((await apply.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await dialog.getByRole("button", { name: "Cancel" }).tap();
      await expect(dialog).toBeHidden();
    });
  }

  test("makes every Statistics view available from the phone tab menu", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/statistics");
    const more = page.getByRole("button", { name: "Más pestañas" });
    await expect(more).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("tab", { name: "Clasificaciones" })).toBeInViewport({ ratio: 1 });
    await more.tap();
    const menu = page.getByRole("menu", { name: "Más pestañas" });
    await expect(menu.getByRole("menuitemradio")).toHaveCount(7);
    await expect(menu.getByRole("menuitemradio", { name: "Resumen" })).toBeChecked();
    await menu.getByRole("menuitemradio", { name: "Costes" }).tap();
    const costs = page.getByRole("tab", { name: "Costes", exact: true });
    await expect(costs).toHaveAttribute("aria-selected", "true");
    await expect(costs).toBeFocused();
    await expect(costs).toBeInViewport({ ratio: 1 });
    await expect(page).toHaveURL(/tab=costs/);
    await more.tap();
    await expect(menu.getByRole("menuitemradio").first()).toBeFocused();
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect(more).toHaveCount(0);
    await expect(menu).toHaveCount(0);
    await expect(costs).toBeFocused();
    await expect(costs).toBeInViewport({ ratio: 1 });
  });
});

test.describe("Statistics and reports", () => {
  test("sizes the chart grid to the space left by the tablet tree", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
    await page.goto("/statistics");
    const tree = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(tree).toBeVisible();
    if ((await tree.getAttribute("aria-expanded")) === "false") await tree.click();
    const panels = page.getByRole("list", { name: "Overview" }).getByRole("listitem");
    const summary = panels.filter({ has: page.getByRole("heading", { name: "Period summary" }) });
    const causes = panels.filter({ has: page.getByRole("heading", { name: "Failure causes" }) });
    await expect(causes).toBeVisible();
    const fraction = async () =>
      (await causes.boundingBox())!.width / (await summary.boundingBox())!.width;
    await expect.poll(fraction).toBe(1);
    await tree.click();
    await expect.poll(fraction).toBeLessThan(0.35);
    await expect(causes.getByRole("button", { name: "Drag Failure causes" })).toBeVisible();
  });

  for (const view of ["Overview", "Rankings"]) {
    test(`keeps printer readings sortable in ${view} on phones`, async ({ page }) => {
      const name = "Workshop Neptune 4 Plus";
      await page.route("**/api/v1/analytics/metrics/monthly_printer_totals**", (route) => {
        const from = new URL(route.request().url()).searchParams.get("from")!;
        const bucket = new Date(Date.parse(from) + 86_400_000).toISOString().slice(0, 10);
        return route.fulfill({
          json: {
            rows: [
              {
                keys: { printer_id: 3, printer_name: name, bucket },
                n: 4,
                values: {
                  completed: { value: 3, n: 3 },
                  failed: { value: 1, n: 1 },
                  filament_g: { value: 400, n: 4 },
                },
              },
            ],
            labels: { printers: { "3": name }, collections: {}, models: {} },
          },
        });
      });
      await page.goto("/statistics");
      if (view === "Rankings")
        await page.getByRole("tab", { name: "Rankings", exact: true }).click();
      const table = page.getByRole("table").filter({ has: page.getByRole("link", { name }) });
      const rate = table.getByRole("columnheader", { name: "Success rate" });
      await expect(rate).toBeVisible();
      await expect(table.getByRole("cell", { name: /^75%/ })).toBeVisible();
      await expect(table.getByRole("link", { name })).toBeVisible();
      expect(await table.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(
        320,
      );
      if (view === "Overview") {
        const strip = table.getByRole("button", { name: /failures on 1 of 1 days/ });
        const cell = strip.locator('[title*="at least one print failed"]');
        await cell.click();
        const detail = page.getByRole("dialog", { name: "Days with failures" });
        await expect(detail).toBeInViewport({ ratio: 1 });
        await expect(detail).toContainText("at least one print failed");
        await detail.getByRole("button", { name: "Next" }).click();
        await expect(detail).toContainText("no finished prints");
        await page.keyboard.press("Escape");
        await expect(strip).toBeFocused();
        await strip.press("Enter");
        await expect(detail).toContainText("at least one print failed");
        await detail.getByRole("button", { name: "Close" }).click();
        await expect(strip).toBeFocused();
      }
      const order = await rate.getAttribute("aria-sort");
      await rate.getByRole("button").click();
      await expect(rate).not.toHaveAttribute("aria-sort", order!);
      await table.getByRole("link", { name }).click();
      await expect(page).toHaveURL(/\/printers\/3/);
    });
  }

  test("fits the statistics range trigger on a small phone", async ({ page }) => {
    await page.goto("/statistics");
    const range = page.getByRole("button", { name: /^Time range:/ });
    await expect(range).toBeInViewport({ ratio: 1 });
    await range.click();
    const dialog = page.getByRole("dialog", { name: "Time range" });
    const apply = dialog.getByRole("button", { name: "Apply" });
    await apply.scrollIntoViewIfNeeded();
    await expect(apply).toBeInViewport({ ratio: 1 });
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });

  for (const [path, name, triggerName] of [
    ["/statistics", "Time range", /^Time range:/],
    ["/statistics?tab=costs&view=reports&currency=USD", "Report period", /–.*USD/],
  ] as const) {
    test(`returns keyboard focus from the ${name} picker`, async ({ page }) => {
      await page.goto(path);
      const trigger = page.getByRole("button", { name: triggerName });
      await trigger.click();
      const picker = page.getByRole("dialog", { name });
      await expect(picker).toBeVisible();
      await page.keyboard.press("Tab");
      await expect(picker.locator(":focus")).toHaveCount(1);
      await page.keyboard.press("Escape");
      await expect(picker).toBeHidden();
      await expect(trigger).toBeFocused();
    });
  }

  test("opens the report calendar above its panel", async ({ page }) => {
    await page.route("**/api/v1/cost-reports?*", (route) =>
      route.fulfill({ status: 503, json: { detail: "unavailable" } }),
    );
    await page.goto("/statistics?tab=costs&view=reports&currency=USD");
    const trigger = page.getByRole("button", { name: /–.*USD/ });
    await expect(trigger).toBeVisible();
    const dates = trigger.getByText(/–/);
    expect(await dates.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await trigger.click();
    const calendar = page.getByRole("dialog", { name: "Report period" });
    await expect(calendar).toBeVisible();
    const apply = calendar.getByRole("button", { name: "Apply" });
    await apply.scrollIntoViewIfNeeded();
    await expect(apply).toBeInViewport({ ratio: 1 });
    expect(await calendar.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });

  test("keeps printer history sortable on a phone", async ({ page }) => {
    const totals = { completed: 7, failed: 1, cancelled: 0, total_cost: 7, known_cost: 7 };
    const revision = {
      file_id: 2,
      filename: "workshop-storage-organizer.gcode",
      model_name: "Storage organizer",
      version: 1,
      label: null,
    };
    await page.route(/\/models\/stats\/prints\/printers\/\d+\?/, (route) =>
      route.fulfill({
        json: {
          totals,
          end_at: "2026-01-31T00:00:00Z",
          revisions: [{ ...totals, revision }],
          has_more: false,
        },
      }),
    );
    await page.route(/\/models\/stats\/prints\/printers\/\d+\/jobs\?/, (route) =>
      route.fulfill({
        json: {
          items: [
            {
              id: 7,
              filename: revision.filename,
              state: "completed",
              revision,
              occurred_at: "2026-01-28T00:00:00Z",
              cost: 1,
              failure_category: null,
            },
          ],
          has_more: false,
        },
      }),
    );
    await page.goto("/statistics");
    await page.getByRole("tab", { name: "Printer history" }).click();
    const summary = page.getByRole("region", { name: "Period summary" });
    const cost = summary.getByText("Frozen filament cost", { exact: true });
    await expect(cost).toBeVisible();
    expect(await cost.evaluate((el) => el.clientWidth)).toBeGreaterThan(200);
    const revisions = page.getByRole("table", { name: "G-code revisions" });
    await revisions.getByRole("button", { name: "Revision", exact: true }).click();
    await expect(
      revisions.getByRole("columnheader", { name: "Revision", exact: true }),
    ).toHaveAttribute("aria-sort", "ascending");
    const view = revisions.getByRole("button", { name: "View jobs" });
    await view.scrollIntoViewIfNeeded();
    await expect(view).toBeInViewport({ ratio: 1 });
    await view.click();
    const jobs = page.getByRole("table", { name: "Print jobs" });
    const filename = jobs.getByRole("cell", { name: /workshop-storage/ });
    await expect(filename).toBeVisible();
    expect(await filename.evaluate((el) => el.clientWidth)).toBeGreaterThan(180);
    await expect(page.getByRole("button", { name: "Clear revision filter" })).toBeVisible();
  });
});
