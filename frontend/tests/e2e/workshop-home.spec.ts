/** Home summarizes the workshop's month and opens the models it added or printed last. */
import { expect, test } from "@playwright/test";
import type { LibraryBrowsePage } from "@/types/library-browse";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";

useMockApi();

const modelName = "skadis_kitchen-roll_screw";

test.describe("Workshop Home", () => {
  test("keeps widgets in their cells while toggling the sidebar", async ({ page }) => {
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: {
          customized: true,
          widgets: [
            { widget: "attention", x: 0, y: 0, w: 6, h: 3 },
            { widget: "clock", x: 6, y: 0, w: 6, h: 3 },
          ],
        },
      }),
    );
    await page.route("**/api/v1/fleet/overview", (route) =>
      route.fulfill({ json: { has_printers: true, running: [], attention: [] } }),
    );
    await page.route("**/api/v1/inbox/attention", (route) => route.fulfill({ json: [] }));
    await page.goto("/home");
    await collapseNavigationSidebar(page);
    const clock = page.locator('[data-widget="clock"]');
    await expect(clock).toBeVisible();
    await clock.evaluate((cell) => {
      cell.addEventListener("transitionrun", (event) => {
        if (
          event instanceof TransitionEvent &&
          event.target === cell &&
          event.propertyName === "transform"
        )
          cell.dataset.slid = "true";
      });
    });

    await page.getByRole("button", { name: "Toggle sidebar", exact: true }).click();
    await expect(page.locator("#collections-pane")).not.toHaveCSS("width", "0px");
    await expect(page.locator("html")).not.toHaveAttribute("data-pane-moving", "");

    await expect(clock).not.toHaveAttribute("data-slid", "true");
  });

  for (const expanded of [false, true]) {
    test(`fits all six monthly figures without scrolling with the sidebar ${expanded ? "open" : "closed"}`, async ({
      page,
    }) => {
      await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
      await page.route("**/api/v1/home/layout", (route) =>
        route.fulfill({
          json: { customized: true, widgets: [{ widget: "print_month", x: 0, y: 0, w: 12, h: 2 }] },
        }),
      );
      await page.route("**/api/v1/models/stats/prints?*", async (route) => {
        const response = await route.fetch();
        await route.fulfill({
          json: {
            ...(await response.json()),
            total_prints: 120,
            total_filament_g: 32500,
            total_print_time_s: 4321800,
            total_cost: 650.25,
            outcomes: { failed: 15, cancelled: 0 },
            cost_over_time: [
              { bucket: "2026-03-10", cost: 400, filament_g: 20000, print_count: 75 },
              { bucket: "2026-03-11", cost: 250.25, filament_g: 12500, print_count: 45 },
            ],
          },
        });
      });
      await page.goto("/home");
      const toggle = page.getByRole("button", { name: "Alternar barra lateral", exact: true });
      await expect(toggle).toBeVisible();
      if ((await toggle.getAttribute("aria-expanded")) !== String(expanded)) await toggle.click();
      await expect(toggle).toHaveAttribute("aria-expanded", String(expanded));
      await expect(page.locator("html")).not.toHaveAttribute("data-pane-moving", "");

      const strip = page.getByRole("region", { name: "Resumen del periodo" });
      await expect(strip.getByText("Impresiones completadas")).toBeVisible();
      await expect(strip.getByText("Coste del filamento")).toBeVisible();
      const charts = strip.getByRole("img");
      await expect(charts).toHaveCount(2);
      await page.evaluate(() => document.fonts.ready);

      expect(
        await charts.evaluateAll((elements) =>
          elements.every((el) => el.getBoundingClientRect().height >= 24),
        ),
      ).toBe(true);
      expect(await strip.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(
        1,
      );
    });
  }

  test("opens a recent model directly from Home", async ({ page }, testInfo) => {
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "recent_models", x: 0, y: 0, w: 12, h: 5 }] },
      }),
    );
    await page.route("**/api/v1/fleet/overview", (route) =>
      route.fulfill({ json: { has_printers: true, running: [], attention: [] } }),
    );
    await page.route("**/api/v1/inbox/attention", (route) => route.fulfill({ json: [] }));

    await page.goto("/home");
    await collapseNavigationSidebar(page);
    const main = page.getByRole("main");
    const models = main.getByRole("region", { name: "Models", exact: true });
    await expect(models.getByRole("link", { name: new RegExp(modelName) })).toBeVisible();
    if (process.env.PRINTSTASH_CAPTURE) {
      await page.screenshot({ path: testInfo.outputPath("workshop-home.png") });
    }
    // The saved layout shows just the workshop’s models.
    await expect(main.getByRole("region", { name: "Last 30 days" })).toHaveCount(0);
    await expect(main.getByRole("region", { name: "Requires attention" })).toHaveCount(0);
    await expect(main.getByRole("region", { name: "In progress" })).toHaveCount(0);
    const model = models.getByRole("link", { name: modelName, exact: true });
    await expect(model.locator("img")).toBeVisible();
    await model.click();
    await expect(page).toHaveURL(/\/models\/1$/);
  });

  test("reopens a recently printed model from the month's summary", async ({ page }, testInfo) => {
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: {
          customized: true,
          widgets: [
            { widget: "print_month", x: 0, y: 0, w: 12, h: 2 },
            { widget: "most_printed", x: 0, y: 2, w: 4, h: 5 },
            { widget: "recent_models", x: 4, y: 2, w: 8, h: 5 },
          ],
        },
      }),
    );
    await page.route("**/api/v1/fleet/overview", (route) =>
      route.fulfill({ json: { has_printers: true, running: [], attention: [] } }),
    );
    await page.route("**/api/v1/inbox/attention", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/v1/models/stats/prints?*", async (route) => {
      const response = await route.fetch();
      const empty = await response.json();
      await route.fulfill({
        json: {
          ...empty,
          total_prints: 18,
          total_filament_g: 1250,
          total_print_time_s: 54_000,
          outcomes: { failed: 2, cancelled: 1 },
          cost_over_time: [
            { bucket: "2026-03-10", cost: null, filament_g: 600, print_count: 8 },
            { bucket: "2026-03-11", cost: null, filament_g: 650, print_count: 10 },
          ],
          top_models: [{ model_id: 1, name: modelName, print_count: 9, total_g: 400 }],
          top_printers: [],
        },
      });
    });
    // The printed order is the browse read sorted by last print; the mock keeps its one model.
    await page.route("**/api/v1/models/browse?*", async (route) => {
      const response = await route.fetch();
      const browse: LibraryBrowsePage = await response.json();
      if (!route.request().url().includes("sort=printed-desc"))
        return route.fulfill({ json: browse });
      const printedAt = new Date(Date.now() - 3 * 3_600_000).toISOString();
      await route.fulfill({
        json: {
          ...browse,
          items: browse.items.map((item) =>
            item.kind !== "model"
              ? item
              : {
                  ...item,
                  model: {
                    ...item.model,
                    print_summary: {
                      layer_height_mm: null,
                      estimated_time_s: null,
                      filament_weight_g: null,
                      material_type: null,
                      slicer_name: null,
                      success_rate: 0.9,
                      last_printed_at: printedAt,
                    },
                  },
                },
          ),
        },
      });
    });

    await page.goto("/home");
    await collapseNavigationSidebar(page);
    const main = page.getByRole("main");
    const summary = main.getByRole("region", { name: "Last 30 days" });
    await expect(summary.getByText("Completed prints").locator("..")).toContainText("18");
    await expect(summary.getByText("Success rate").locator("..")).toContainText("90");
    await expect(summary.getByText("Filament used").locator("..")).toContainText("1.25 kg");
    const figures = summary.getByRole("region", { name: "Period summary" });
    expect(await figures.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(
      1,
    );
    await expect(main.getByRole("list", { name: "Most printed" })).toContainText(modelName);

    const models = main.getByRole("region", { name: "Models", exact: true });
    await models.getByRole("tab", { name: "Recently printed" }).click();
    await expect(models.getByRole("tab", { name: "Recently printed" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const model = models.getByRole("link", { name: new RegExp(modelName) });
    await expect(model).toContainText("Printed 3h ago");
    await expect(model).toContainText("90% success");
    if (process.env.PRINTSTASH_CAPTURE) {
      await page.screenshot({ path: testInfo.outputPath("workshop-home-printed.png") });
    }
    await model.click();
    await expect(page).toHaveURL(/\/models\/1$/);
  });

  test("guides a new workshop through setup until it is put away", async ({ page }, testInfo) => {
    await page.route("**/api/v1/fleet/overview", (route) =>
      route.fulfill({ json: { has_printers: false, running: [], attention: [] } }),
    );
    await page.route("**/api/v1/inbox/attention", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/v1/models/browse?*", async (route) => {
      const response = await route.fetch();
      const browse: LibraryBrowsePage = await response.json();
      await route.fulfill({ json: { ...browse, items: [], total: 0, next_cursor: null } });
    });
    await page.route("**/api/v1/filament-profiles", (route) => route.fulfill({ json: [] }));
    await page.route("**/api/v1/admin/users", async (route) => {
      const response = await route.fetch();
      const users: unknown[] = await response.json();
      await route.fulfill({ json: users.slice(0, 1) });
    });

    await page.goto("/home");
    await collapseNavigationSidebar(page);
    const main = page.getByRole("main");
    const setup = main.getByRole("region", { name: "Set up your workshop" });
    await expect(setup).toContainText("0 of 6 done");
    // An empty library leaves the steps to say how to fill it.
    await expect(main.getByRole("region", { name: "Models", exact: true })).toHaveCount(0);
    if (process.env.PRINTSTASH_CAPTURE) {
      await page.screenshot({ path: testInfo.outputPath("workshop-home-setup.png") });
    }
    await setup.getByRole("link", { name: "Add printer" }).click();
    await expect(page).toHaveURL((url) => url.pathname === "/printers");
    await page.goBack();
    await setup.getByRole("button", { name: "Don’t show this" }).click();
    await expect(setup).toHaveCount(0);
    await page.reload();
    await expect(main.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(setup).toHaveCount(0);
  });
});
