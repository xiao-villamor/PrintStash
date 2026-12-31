/** A first-run choice carries over to Settings and later visits in this browser. */
import { expect, test } from "@playwright/test";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";

useMockApi("default");

test.describe("Startup page", () => {
  test("uses the startup page chosen during setup until Settings changes it", async ({ page }) => {
    await page.route("**/api/v1/setup/prepare-storage", (route) =>
      route.fulfill({ json: { ready: true, storage_provider: "local", checks: [] } }),
    );
    await page.goto("/getting-started");
    await collapseNavigationSidebar(page);
    await expect(page.getByText("Account and storage ready")).toBeVisible();
    const choice = page.getByRole("combobox", { name: "On startup" });
    await expect(choice).toHaveValue("/home");
    await choice.selectOption({ label: "Library" });
    await page.goto("/");
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
    await page.goto("/settings?section=design");
    await expect(choice).toHaveValue("/");
    await choice.selectOption({ label: "Home" });
    await page.goto("/");
    await expect(page).toHaveURL(/\/home$/);
  });
});
