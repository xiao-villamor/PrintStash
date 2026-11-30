/**
 * A filter that lives in the URL rather than in component state.
 *
 * Filters are URL-restorable so a user can share or bookmark a view, which means the
 * round trip is the contract: applying a filter writes the URL, loading that URL restores
 * the filter, and clearing it removes both. A filter that only lives in state looks
 * identical until somebody reloads.
 */
import { test, expect } from "./helpers";
import { ingestModelFixture, modelCard, openFilters } from "./util";
import { settleLibraryRead } from "../e2e/_library";

test.describe("structured filters", () => {
  test("artifact filter is URL-restorable and clearable", async ({ page }) => {
    const stamp = Date.now();
    const gcode = `e2e-filter-gcode-${stamp}`;
    const mesh = `e2e-filter-mesh-${stamp}`;

    await ingestModelFixture(page, gcode, "gcode");
    await ingestModelFixture(page, mesh, "stl");

    await page.goto("/");
    await settleLibraryRead(page, modelCard(page, gcode));
    await expect(modelCard(page, mesh)).toBeVisible();
    await openFilters(page);
    const filters = page.getByRole("dialog", { name: "Filter Models", exact: true });
    await filters.getByRole("button", { name: "File type", exact: true }).click();
    await filters.getByRole("checkbox", { name: "G-code", exact: true }).click();
    await page.keyboard.press("Escape");
    await expect(page).toHaveURL(/file_type=gcode/);
    await expect(modelCard(page, gcode)).toBeVisible();
    await expect(modelCard(page, mesh)).toHaveCount(0);

    // A full reload preserves the canonical repeated-filter query and results.
    await page.reload();
    await settleLibraryRead(page, modelCard(page, gcode));
    await expect(page).toHaveURL(/file_type=gcode/);
    await expect(modelCard(page, gcode)).toBeVisible();
    await expect(modelCard(page, mesh)).toHaveCount(0);

    await page.getByRole("button", { name: "Clear all", exact: true }).click();
    await expect(page).not.toHaveURL(/file_type=/);
    await expect(modelCard(page, gcode)).toBeVisible();
    await expect(modelCard(page, mesh)).toBeVisible();
  });
});
