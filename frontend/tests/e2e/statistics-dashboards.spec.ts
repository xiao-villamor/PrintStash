/** A user builds a Statistics dashboard and finds it again after a reload. */
import { expect, test } from "@playwright/test";
import { collectPageProblems, useMockApi } from "./_setup";

useMockApi();

test.describe("Statistics dashboards", () => {
  for (const [width, height] of [
    [320, 568],
    [568, 320],
  ] as const) {
    test(`offers whole panel previews at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto("/statistics");
      await page.getByRole("button", { name: "Add panels" }).click();
      const dialog = page.getByRole("dialog", { name: "Add panels" });
      await dialog.getByRole("button", { name: /Quality/ }).click();
      const check = dialog.getByRole("checkbox", { name: "Failure causes" });
      await check.scrollIntoViewIfNeeded();
      await expect(check).toBeInViewport({ ratio: 1 });
      const areas = await check.evaluate((el) => {
        const heights = [];
        for (let node = el.parentElement; node; node = node.parentElement) {
          if (
            node.scrollHeight > node.clientHeight + 1 &&
            getComputedStyle(node).overflowY === "auto"
          ) {
            heights.push(node.clientHeight);
          }
          if (node.role === "dialog") break;
        }
        return heights;
      });
      expect(areas).toHaveLength(1);
      expect(areas[0]).toBeGreaterThan(200);
      await check.click();
      await expect(dialog.getByRole("button", { name: "Add 1 panel" })).toBeEnabled();
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toBeHidden();
    });
  }

  test("keeps a dashboard's panels after a reload", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.goto("/statistics?tab=dashboards");

    await page.getByRole("button", { name: "Create dashboard" }).click();
    const naming = page.getByRole("dialog", { name: "New dashboard" });
    await naming.getByRole("textbox", { name: "Name" }).fill("Morning check");
    await naming.getByRole("button", { name: "Create dashboard" }).click();

    const adding = page.getByRole("dialog", { name: "Add panels" });
    await adding.getByRole("button", { name: /Quality/ }).click();
    await adding.getByRole("checkbox", { name: "Failure causes" }).click();
    await adding.getByRole("button", { name: "Add 1 panel" }).click();

    const causes = page.getByRole("list", { name: "Failure causes" });
    await expect(causes.getByRole("listitem")).toHaveText([/Adhesion\s*4/, /Nozzle clog\s*2/]);

    await page.reload();

    await expect(page.getByRole("tab", { name: "Morning check 1", selected: true })).toBeVisible();
    await expect(page.getByRole("region", { name: "Failure causes" })).toBeVisible();
    expect(problems).toEqual([]);
  });

  test("keeps a change to the overview until it is reset", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.goto("/statistics");
    const fleet = page.getByRole("region", { name: "Printers against the fleet" });
    await expect(fleet).toBeVisible();

    await page.getByRole("button", { name: "Actions for Printers against the fleet" }).click();
    await page.getByRole("menuitem", { name: "Remove panel" }).click();
    await expect(fleet).toHaveCount(0);
    await page.reload();

    await expect(page.getByRole("region", { name: "Failure causes" })).toBeVisible();
    await expect(fleet).toHaveCount(0);
    await page.getByRole("button", { name: "Reset to default" }).click();
    await page
      .getByRole("dialog", { name: "Reset the overview?" })
      .getByRole("button", { name: "Reset to default" })
      .click();
    await expect(fleet).toBeVisible();
    expect(problems).toEqual([]);
  });
});
