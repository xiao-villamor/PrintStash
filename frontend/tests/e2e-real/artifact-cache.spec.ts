/** Administrator cache controls persist policy without confusing clear with disable. */
import { test, expect } from "./helpers";

test.describe("remote Artifact cache", () => {
  test("reviews a cache policy conflict in the browser", async ({ page, context }) => {
    await page.goto("/settings?section=storage");
    await page.getByRole("button", { name: "Storage", exact: true }).click();
    await page.getByRole("tab", { name: "Local copies", exact: true }).click();
    await page.getByRole("tab", { name: "Limits" }).click();
    const maximum = page.getByRole("spinbutton", { name: "Files to keep at most" });
    await maximum.fill("120");
    const other = await context.newPage();
    try {
      await other.goto("/settings?section=storage");
      await other.getByRole("button", { name: "Storage", exact: true }).click();
      await other.getByRole("tab", { name: "Local copies", exact: true }).click();
      await other.getByRole("tab", { name: "Limits" }).click();
      await other.getByRole("spinbutton", { name: "Files to keep at most" }).fill("140");
      await other.getByRole("button", { name: "Save", exact: true }).click();
      await expect(other.getByText("Settings for local copies saved.")).toBeVisible();
      await page.getByRole("button", { name: "Save", exact: true }).click();
      await expect(maximum).toHaveValue("120");
      await page.getByRole("button", { name: "Review current values", exact: true }).click();
      await page.getByRole("button", { name: "Use current values", exact: true }).click();
      await expect(maximum).toHaveValue("140");
      await page.getByRole("button", { name: "Use server defaults" }).click();
      await expect(maximum).toHaveValue("10000");
    } finally {
      await other.close();
    }
  });
  test("manages cache policy through Settings", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("button", { name: "Storage", exact: true }).click();
    await page.getByRole("tab", { name: "Local copies", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Local copies of remote files" })).toBeVisible();
    await expect(page.getByRole("switch", { name: "Keep local copies" })).toBeVisible();
    await page.getByRole("tab", { name: "Limits" }).click();
    await page.getByRole("spinbutton", { name: "Files to keep at most" }).fill("125");
    await page.getByRole("spinbutton", { name: "Use at most (GB)" }).fill("2.5");
    const saved = page.waitForResponse(
      (response) =>
        response.url().endsWith("/api/v1/config/artifact-cache") &&
        response.request().method() === "PUT",
    );
    await page.getByRole("button", { name: "Save", exact: true }).click();
    const saveResponse = await saved;
    expect(saveResponse.ok()).toBe(true);
    const savedPolicy = (await saveResponse.json()).policy;
    expect(savedPolicy.max_entries).toBe(125);
    expect(savedPolicy.max_bytes).toBe(2.5 * 1024 ** 3);
    await expect(page.getByText("Settings for local copies saved.")).toBeVisible();
    await page.reload();
    await page.getByRole("button", { name: "Storage", exact: true }).click();
    await page.getByRole("tab", { name: "Local copies", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Local copies of remote files" })).toBeVisible();
    await page.getByRole("tab", { name: "Limits" }).click();
    await expect(page.getByRole("spinbutton", { name: "Files to keep at most" })).toHaveValue(
      "125",
    );
    await expect(page.getByRole("spinbutton", { name: "Use at most (GB)" })).toHaveValue("2.5");
    await page.getByRole("button", { name: "Delete local copies" }).click();
    await expect(page.getByText(/0 MB cached/)).toBeVisible();
    await page.getByRole("button", { name: "Use server defaults" }).click();
    await expect(page.getByRole("spinbutton", { name: "Files to keep at most" })).toHaveValue(
      "10000",
    );
    await expect(page.getByRole("spinbutton", { name: "Use at most (GB)" })).toHaveValue("10");
  });
});
