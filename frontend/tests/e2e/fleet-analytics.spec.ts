/**
 * Fleet analytics explains the period: the fleet's headline use and each
 * printer's states on a shared time axis, and the tab survives a reload.
 */
import { expect, test } from "@playwright/test";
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

test.describe("Fleet analytics", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/analytics/fleet/history*", (route) =>
      route.fulfill({ json: HISTORY }),
    );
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
