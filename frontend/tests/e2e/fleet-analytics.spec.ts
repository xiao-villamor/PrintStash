/**
 * Fleet analytics explains the period: the fleet's headline use and each
 * printer's states on a shared time axis, and the tab survives a reload.
 */
import { expect, test } from "@playwright/test";
import { localeDefinitions } from "../../src/locales/catalogs";
import { PIXEL_9 } from "../playwright-mobile";
import { useMockApi } from "./_setup";

useMockApi();

const START = Date.parse("2026-03-01T00:00:00Z");
const at = (hour: number) => new Date(START + hour * 3_600_000).toISOString();

/** Voron prints for one hour and idles for one; Mk4 is offline throughout. */
const HISTORY = {
  starts_at: at(0),
  ends_at: at(2),
  t: [at(0), at(1)],
  rows: [
    {
      printer_id: 4,
      name: "Voron",
      utilization: [
        { printing_seconds: 3600, available_seconds: 3600, rate: 1 },
        { printing_seconds: 0, available_seconds: 3600, rate: 0 },
      ],
      state: [
        { printer_id: 4, starts_at: at(0), ends_at: at(1), state: "printing" },
        { printer_id: 4, starts_at: at(1), ends_at: at(2), state: "idle" },
      ],
    },
    {
      printer_id: 5,
      name: "Mk4",
      utilization: [
        { printing_seconds: 0, available_seconds: 0, rate: null },
        { printing_seconds: 0, available_seconds: 0, rate: null },
      ],
      state: [{ printer_id: 5, starts_at: at(0), ends_at: at(2), state: "offline" }],
    },
  ],
};

// A rolling week that starts at noon includes two partial days.
const dates = Array.from({ length: 8 }, (_, i) => at((i + 9) * 24));
const week = {
  starts_at: at(9 * 24 + 12),
  ends_at: at(16 * 24 + 12),
  t: dates,
  rows: Array.from({ length: 4 }, (_, i) => ({
    printer_id: i + 1,
    name: `Printer ${i + 1}`,
    state: [],
    utilization: dates.map(() => HISTORY.rows[0].utilization[0]),
  })),
};

test.describe("Fleet analytics", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({ json: HISTORY }),
    );
  });

  test("fits the activity timeline on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto("/printers?tab=analytics");
    const activity = page.getByRole("region", { name: "Printer activity" });
    const track = activity.getByRole("group", { name: "Voron: Printer activity" });
    await expect(track).toBeVisible();
    expect(await activity.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    expect(await track.evaluate((el) => el.clientWidth)).toBeGreaterThan(200);
  });

  test.describe("Touch activity", () => {
    test.use(PIXEL_9);

    test("shows the tapped printer activity interval on a phone", async ({ page }) => {
      await page.goto("/printers?tab=analytics");
      const activity = page.getByRole("region", { name: "Printer activity" });
      const track = activity.getByRole("group", { name: "Voron: Printer activity" });
      const detail = activity.getByRole("tooltip");
      await track.locator('[data-state="idle"]').tap();
      await expect(detail).toContainText("Idle");
      await expect(detail).toBeInViewport({ ratio: 1 });
      await track.locator('[data-state="printing"]').tap();
      await expect(detail).toContainText("Printing");
      await page.keyboard.press("Escape");
      await expect(detail).toBeHidden();
    });
  });

  test("fits the full utilization period on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    const row = HISTORY.rows[0];
    const t = Array.from({ length: 25 }, (_, i) => at(i));
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({
        json: {
          ...HISTORY,
          t,
          ends_at: at(24),
          rows: [{ ...row, utilization: t.map(() => row.utilization[0]) }],
        },
      }),
    );
    await page.goto("/printers?tab=analytics");
    const table = page.getByRole("table", { name: "Printer utilization" });
    await table.scrollIntoViewIfNeeded();
    await expect(table).toBeInViewport({ ratio: 1 });
    const headers = table.getByRole("columnheader");
    const labels = await headers.evaluateAll((items) =>
      items.slice(1, -1).flatMap((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const rect = range.getBoundingClientRect();
        return el.querySelector("span")?.offsetWidth === 1
          ? []
          : [{ left: rect.left, right: rect.right }];
      }),
    );
    expect(labels.length).toBeGreaterThan(1);
    expect(labels.every((label, i) => i === 0 || label.left > labels[i - 1].right)).toBe(true);
    await expect(table.getByRole("cell").last()).toBeInViewport({ ratio: 1 });
  });

  test.describe("Weekly Home chart", () => {
    test.use(PIXEL_9);
    test.beforeEach(async ({ page }) => {
      await page.route("**/api/v1/home/layout", (route) =>
        route.fulfill({
          json: { customized: true, widgets: [{ widget: "utilization", x: 0, y: 0, w: 8, h: 4 }] },
        }),
      );
      await page.route("**/api/v1/analytics/fleet/history*", (route) =>
        route.fulfill({ json: week }),
      );
    });

    test("shows the full workshop week on a phone Home page", async ({ page }) => {
      await page.goto("/home");
      const table = page.getByRole("table", { name: "Printer utilization" });
      await table.scrollIntoViewIfNeeded();
      const printers = table.getByRole("rowheader");
      await expect(printers).toHaveCount(5);
      await expect(printers.first()).toBeInViewport({ ratio: 1 });
      await expect(printers.last()).toBeInViewport({ ratio: 1 });
    });

    for (const locale of Object.keys(localeDefinitions)) {
      test(`separates adjacent dates in the phone week for ${locale}`, async ({ page }) => {
        await page.addInitScript((code) => localStorage.setItem("printstash.locale", code), locale);
        await page.goto("/home");
        const headings = page.getByRole("table").getByRole("columnheader");
        await expect(headings).toHaveCount(10);
        await page.evaluate(() => document.fonts.ready);
        const labels = await headings.evaluateAll((items) =>
          items.slice(1, -1).map((heading) => {
            const text = document.createRange();
            text.selectNodeContents(heading);
            const { left, right } = text.getBoundingClientRect();
            return { left, right };
          }),
        );
        for (const [i, label] of labels.entries()) {
          expect(label.right).toBeGreaterThan(label.left);
          if (i) expect(label.left - labels[i - 1].right).toBeGreaterThanOrEqual(4);
        }
      });
    }
  });

  test("fits three-digit Spanish utilization in each daily cell", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({ json: { ...week, rows: week.rows.slice(0, 1) } }),
    );
    await page.goto("/printers?tab=analytics");
    await page.getByRole("tab", { name: "7 días" }).click();
    const cells = page
      .getByRole("table", { name: "Utilización de impresoras" })
      .getByRole("button");
    await expect(cells).toHaveCount(8);
    await page.evaluate(() => document.fonts.ready);
    await expect(cells.first()).toHaveText("100 %");
    const sizes = await cells.evaluateAll((items) =>
      items.map((cell) => {
        const text = document.createRange();
        text.selectNodeContents(cell);
        return {
          label: text.getBoundingClientRect().width,
          space: cell.getBoundingClientRect().width,
        };
      }),
    );
    expect(sizes.filter(({ label, space }) => label > space)).toEqual([]);
  });

  test("reads adjacent hours from one tap on the utilization strip", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    const row = HISTORY.rows[0];
    const t = Array.from({ length: 24 }, (_, i) => at(i));
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({
        json: {
          ...HISTORY,
          t,
          ends_at: at(24),
          rows: [{ ...row, utilization: t.map((_, i) => row.utilization[i % 2]) }],
        },
      }),
    );
    await page.goto("/printers?tab=analytics");
    const table = page.getByRole("table", { name: "Printer utilization" });
    const hours = table.getByRole("cell");
    const first = hours.nth(12);
    const second = hours.nth(13);
    await first.click();
    const detail = page.getByRole("dialog", { name: "Printer utilization" });
    await expect(detail).toBeInViewport({ ratio: 1 });
    await expect(detail).toContainText((await first.getAttribute("title"))!);
    await detail.getByRole("button", { name: "Next" }).click();
    await expect(detail).toContainText((await second.getAttribute("title"))!);
    await detail.getByRole("button", { name: "Previous" }).click();
    await expect(detail).toContainText((await first.getAttribute("title"))!);
    await page.keyboard.press("Escape");
    await expect(detail).not.toBeVisible();
    await expect(first.getByRole("button")).toBeFocused();
  });

  test("shows the full German phone print duration", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "de"));
    const t = Array.from({ length: 20 }, (_, i) => at(i));
    const utilization = t.map((_, i) => {
      const seconds = i === 19 ? 960 : 3600;
      return { printing_seconds: seconds, available_seconds: 3600, rate: seconds / 3600 };
    });
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({
        json: { ...HISTORY, t, ends_at: at(20), rows: [{ ...HISTORY.rows[0], utilization }] },
      }),
    );
    await page.goto("/printers?tab=analytics");
    const summary = page.getByRole("region", { name: "Zeitraumübersicht" });
    await expect(summary).toContainText(/19\s*Std. 16\s*Min./);
    expect(await summary.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });

  test("summarises the period across the fleet", async ({ page }) => {
    await page.goto("/printers");
    await page.getByRole("tab", { name: "Fleet analytics" }).click();

    await expect(page.getByText("Busiest: Voron")).toBeVisible();
    const activity = page.getByRole("region", { name: "Printer activity" });
    await expect(activity.getByRole("group", { name: "Voron: Printer activity" })).toBeVisible();
  });

  test("shows the interval under the pointer", async ({ page }) => {
    await page.goto("/printers?tab=analytics");
    const track = page.getByRole("group", { name: "Voron: Printer activity" });
    const print = track.locator('[data-state="printing"]');
    await print.hover();
    const tooltip = page.getByRole("tooltip");
    await expect(tooltip).toContainText("Printing");
    await expect(tooltip).toContainText("1 hr");
    await expect(tooltip).toContainText(/\d+:00:00.+–.+\d+:00:00/);
    await track.locator('[data-state="idle"]').hover();
    await expect(tooltip).toContainText("Idle");
    await page.mouse.move(0, 0);
    await expect(tooltip).toBeHidden();
  });

  test("preserves the scale of a one-second print at the period boundary", async ({ page }) => {
    const printer = HISTORY.rows[0]!;
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({
        json: {
          ...HISTORY,
          rows: [
            {
              ...printer,
              state: [
                { printer_id: 4, state: "printing", starts_at: at(2 - 1 / 3600), ends_at: at(2) },
              ],
              utilization: [
                { printing_seconds: 0, available_seconds: 0, rate: null },
                { printing_seconds: 1, available_seconds: 1, rate: 1 },
              ],
            },
          ],
        },
      }),
    );
    await page.goto("/printers?tab=analytics");

    const track = page.getByRole("group", { name: "Voron: Printer activity" });
    const mark = track.locator('[data-state="printing"]');
    const bounds = await track.boundingBox();
    const print = await mark.boundingBox();
    expect(print!.width).toBeCloseTo(bounds!.width / 7200, 1);
    expect(print!.x + print!.width).toBeCloseTo(bounds!.x + bounds!.width, 1);
    await track.hover({ position: { x: bounds!.width - 1, y: 10 } });
    await expect(page.getByRole("tooltip")).toContainText("1 sec");
  });

  test("reopens after a reload", async ({ page }) => {
    await page.goto("/printers");
    await page.getByRole("tab", { name: "Fleet analytics" }).click();
    await expect(page).toHaveURL(/[?&]tab=analytics/);

    await page.reload();

    await expect(page.getByRole("tab", { name: "Fleet analytics" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(page.getByRole("region", { name: "Printer activity" })).toBeVisible();
  });
});
