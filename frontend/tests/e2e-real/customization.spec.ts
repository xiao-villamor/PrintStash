/**
 * The display choices a user makes once and expects to keep.
 *
 * Metadata visibility and card metric slots are stored per user and read on every grid
 * render, so the failure mode is quiet: the setting appears to save, and comes back
 * wrong after a reload. Every case here therefore reloads the page before asserting.
 */
import { test, expect } from "./helpers";

test.describe("appearance customization", () => {
  test("model metadata visibility toggle persists across reload", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("button", { name: "Appearance" }).click();

    const preference = page.getByRole("checkbox", { name: "Supports", exact: true });
    await expect(preference).toBeVisible();
    const visible = await preference.isChecked();
    await preference.setChecked(!visible);
    await expect(preference).toBeChecked({ checked: !visible });

    await page.reload();
    await page.getByRole("button", { name: "Appearance" }).click();
    await expect(preference).toBeChecked({ checked: !visible });
  });

  test("model card metric slot selection persists, and reset restores defaults", async ({
    page,
  }) => {
    await page.goto("/settings?section=design");

    const first = () => page.getByRole("combobox", { name: "Metric 1", exact: true });
    await first().selectOption("material");
    await expect(first()).toHaveValue("material");

    await page.reload();
    await expect(first()).toHaveValue("material");

    await page.getByRole("button", { name: "Reset metrics", exact: true }).click();
    await expect(first()).not.toHaveValue("material");
  });
});
