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
    await expect(activity.getByText("50% printing · 1 hr")).toBeVisible();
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
