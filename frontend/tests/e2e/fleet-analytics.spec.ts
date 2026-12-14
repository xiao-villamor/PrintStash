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
    await expect(
      activity.getByRole("img", { name: "Voron: printing 1 hr, idle 1 hr" }),
    ).toBeVisible();
    const row = activity.getByRole("row", { name: /^Voron/ });
    await expect(row.getByRole("cell").nth(1)).toHaveText("1 hr");
  });

  test("keeps a brief print visible at the end of the period", async ({ page }) => {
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

    const track = page.getByRole("img", { name: /^Voron: printing <1 min/ });
    const mark = track.getByTitle(/^printing/);
    await expect(mark).toBeVisible();
    const bounds = await track.boundingBox();
    const print = await mark.boundingBox();
    expect(print!.width).toBeGreaterThanOrEqual(8);
    expect(print!.x + print!.width).toBeLessThanOrEqual(bounds!.x + bounds!.width);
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
