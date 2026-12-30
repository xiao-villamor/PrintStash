/** The printer history lets an admin correct a recording without deleting the original. */
import { expect, test } from "@playwright/test";
import type { PrinterRead } from "../../src/types";
import { useMockApi } from "./_setup";
import { collapseNavigationSidebar } from "../e2e-real/util";

test.describe("Bambu timelapses", () => {
  useMockApi();
  test("removes only the saved timelapse from printer history", async ({ page }) => {
    const file = {
      name: "video_2026-06-03_17-00-00.mp4",
      size_bytes: 25253112,
      delete_etag: '"tag"',
    };
    let saved = false;
    await page.route(/\/api\/v1\/printers(\/3)?(\?.*)?$/, async (route) => {
      const response = await route.fetch();
      const data = await response.json();
      const bambu = (p: PrinterRead) => ({ ...p, name: "X1 Carbon", provider: "bambu_lan" });
      await route.fulfill({ response, json: Array.isArray(data) ? data.map(bambu) : bambu(data) });
    });
    await page.route("**/printers/3/card/timelapse?*", (route) => route.fulfill({ json: [file] }));
    await page.route("**/printers/3/jobs/1/timelapse", async (route) => {
      if (route.request().method() === "POST") {
        expect(route.request().postDataJSON()).toEqual(file);
        saved = true;
      }
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify(
          saved ? { token: "recording", name: file.name, state: "ready" } : null,
        ),
      });
    });
    await page.route("**/printers/3/jobs/1/timelapse/recording", (route) => {
      expect(route.request().method()).toBe("DELETE");
      saved = false;
      return route.fulfill({ status: 204 });
    });
    await page.goto("/printers/3?tab=jobs");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Timelapse", exact: true }).click();
    await expect(page.getByText(file.name)).toBeVisible();
    await page.getByRole("button", { name: "Attach", exact: true }).click();
    await expect(page.getByRole("button", { name: "Remove copy" })).toBeVisible();
    await page.getByRole("button", { name: "Remove copy" }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(page.getByRole("button", { name: "Attach", exact: true })).toBeVisible();
    expect(saved).toBe(false);
  });
});
