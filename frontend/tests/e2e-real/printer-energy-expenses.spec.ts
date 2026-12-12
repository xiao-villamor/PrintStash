/** Administrative electricity settings and expenses persist through the real application. */
import { expect, test } from "./helpers";
import { collapseNavigationSidebar } from "./util";

test.describe("Production expenses", () => {
  test("persists a packaging template scoped only to shipments", async ({ page }) => {
    const label = `Shipping box ${Date.now()}`;
    await page.goto("/statistics?tab=costs&view=expenses");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "New template" }).click();
    const dialog = page.getByRole("dialog", { name: "New template" });
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByLabel("Expense label").fill(label);
    await dialog.getByRole("combobox", { name: "Category" }).selectOption("packaging");
    await dialog.getByLabel("Amount", { exact: true }).fill("1,15");
    await dialog.getByRole("checkbox", { name: "Per attempt" }).click();
    await dialog.getByRole("checkbox", { name: "Per shipment" }).click();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    const actions = page.getByRole("button", { name: label });
    await expect(actions).toBeVisible();
    await page.reload();
    await actions.click();
    await page.getByRole("menuitem", { name: "Revise template" }).click();
    const revision = page.getByRole("dialog", { name: "Revise template" });
    await expect(revision.getByRole("combobox", { name: "Category" })).toHaveValue("packaging");
    await expect(revision.getByRole("checkbox", { name: "Per shipment" })).toBeChecked();
    await expect(revision.getByRole("checkbox", { name: "Per attempt" })).not.toBeChecked();
    await expect(revision.getByLabel("Amount", { exact: true })).toHaveValue(/^1[.,]150*$/);
    await page.keyboard.press("Escape");
    await actions.click();
    await page.getByRole("menuitem", { name: "Archive template" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Archive template" }).click();
    await expect(actions).toHaveCount(0);
  });

  test("shows Home Assistant connection setup without contacting a meter", async ({ page }) => {
    await page.goto("/settings?section=energy");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Add connection" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Token", { exact: true })).toHaveAttribute("type", "password");
    await dialog.getByRole("checkbox", { name: "Allow unencrypted HTTP" }).click();
    await expect(dialog.getByText(/HTTP can expose credentials/)).toBeVisible();
  });

  test("downloads a report reconciled to the recorded period expense", async ({ page }) => {
    const reference = `Workshop rent ${Date.now()}`;
    await page.goto("/statistics?tab=costs&view=expenses");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Record period expense" }).click();
    const dialog = page.getByRole("dialog", { name: "Record period expense" });
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByLabel("Period reference").fill(reference);
    await dialog.getByLabel("Period start (local time)").fill("2025-03-01T00:00");
    await dialog.getByLabel("Period end (exclusive, local time)").fill("2025-04-01T00:00");
    await dialog.getByLabel("Expense date (local time)").fill("2025-03-06T09:00");
    await dialog.getByRole("button", { name: "Add expense" }).click();
    await dialog.getByLabel("Label", { exact: true }).fill("Rental");
    await dialog.getByLabel("Amount", { exact: true }).fill("14.65");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog", { name: reference })).toBeVisible();
    await page.goto("/statistics?tab=costs&view=reports");
    await page.getByLabel("From", { exact: true }).fill("2025-03-01");
    await page.getByLabel("Through (inclusive)").fill("2025-03-31");
    await page.getByLabel("Currency code").fill("EUR");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page.getByRole("region", { name: "Period expenses" })).toContainText(
      "14.650000 EUR",
    );
    const attempts = await page
      .getByRole("region", { name: "Attempts", exact: true })
      .boundingBox();
    const manufacturing = await page
      .getByRole("region", { name: "Manufacturing cost", exact: true })
      .boundingBox();
    expect(attempts).not.toBeNull();
    expect(manufacturing).not.toBeNull();
    expect(manufacturing!.x).toBeGreaterThan(attempts!.x + attempts!.width);
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download CSV ZIP" }).click();
    expect((await download).suggestedFilename()).toBe("cost-report.zip");
  });
});
