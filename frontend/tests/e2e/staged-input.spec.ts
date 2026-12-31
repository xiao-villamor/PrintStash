/*
 * Discarding retained ZIP input from the Notifications tray.
 *
 * The confirmation is a dialog portaled outside the tray. Real browser focus and
 * pointer events used to close the tray as the dialog opened, which unmounted
 * the confirmation before the discard request was sent.
 *
 * The 204 is asserted directly: Chromium reports any fetch answered with 204
 * through the dev proxy as ERR_ABORTED, so the page-problem collector would
 * flag a successful discard.
 */
import { expect, test, type Page } from "@playwright/test";

import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";

useMockApi();

const staging = {
  retained_bytes: 654 * 1024 * 1024,
  lease_count: 1,
  earliest_expiry: "2026-12-10T21:48:00Z",
  discard_available: true,
};

/** The tray row an archive upload leaves behind once its Job ended with input retained. */
async function seedStagedTask(page: Page) {
  await page.addInitScript((staged) => {
    localStorage.setItem("printstash:task-owner:v1", "1");
    localStorage.setItem(
      "printstash:import-tasks:v1",
      JSON.stringify([
        {
          id: "archive-task-1",
          title: "Prepare PrintData.zip",
          status: "completed",
          progress: 100,
          createdAt: Date.now(),
          updatedAt: Date.now(),
          jobId: "archive-job-1",
          jobKind: "ingest.archive",
          staging: staged,
        },
      ]),
    );
  }, staging);
}

test.describe("staged ZIP input in Notifications", () => {
  test("discards staged ZIP input from the Notifications tray", async ({ page }) => {
    await seedStagedTask(page);
    await page.goto("/");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: /^Notifications/ }).click();
    const tray = page.getByRole("dialog", { name: "Notifications" });
    await tray.getByRole("button", { name: "Discard staged input" }).click();

    const confirm = page.getByRole("dialog", { name: "Discard staged input?" });
    await expect(confirm).toBeVisible();
    await expect(tray).toBeVisible();
    const discard = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        response.url().endsWith("/api/v1/jobs/archive-job-1/discard-staging"),
    );
    await confirm.getByRole("button", { name: "Discard staged input" }).click();
    expect((await discard).status()).toBe(204);

    await expect(confirm).toHaveCount(0);
    await expect(tray).toBeVisible();
    await expect(tray.getByText(/Retained input/)).toHaveCount(0);
  });

  test("keeps the tray open when Escape dismisses the discard confirmation", async ({ page }) => {
    await seedStagedTask(page);

    await page.goto("/");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: /^Notifications/ }).click();
    const tray = page.getByRole("dialog", { name: "Notifications" });
    const discard = tray.getByRole("button", { name: "Discard staged input" });
    await discard.click();
    await expect(page.getByRole("dialog", { name: "Discard staged input?" })).toBeVisible();

    await page.keyboard.press("Escape");

    await expect(page.getByRole("dialog", { name: "Discard staged input?" })).toHaveCount(0);
    await expect(tray).toBeVisible();
    await expect(discard).toBeFocused();
  });
});
