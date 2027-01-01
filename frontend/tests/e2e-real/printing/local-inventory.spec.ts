/** A workshop without Spoolman can weigh a roll and trace its balance after reloading. */
import { expect, SOURCE_ADMIN, test } from "../installations/fixtures";
import { collapseNavigationSidebar } from "../util";

test.describe("Local inventory", () => {
  test("a weighed roll retains its movement history after reload", async ({ site }) => {
    const installation = await site.install("materials", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    const externalReads: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/v1/spoolman")) externalReads.push(path);
    });
    await page.goto("/materials");
    const dialog = page.getByRole("dialog");
    const roll = page.getByRole("row", { name: /Ocean PLA/ });
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    await test.step("Register the roll", async () => {
      await expect(page.getByText(/can’t switch to Spoolman later/)).toBeVisible();
      await page.getByRole("button", { name: "Add spool" }).click();
      await dialog.getByLabel("Name", { exact: true }).fill("Ocean PLA");
      await dialog.getByLabel("Material", { exact: true }).fill("PLA");
      await dialog.getByLabel("Starting weight (g)").fill("1000");
      await dialog.getByLabel("Remaining weight (g)").fill("1000");
      await dialog.getByLabel("Tare (g)").fill("200");
      await save.click();
      await expect(roll).toBeVisible();
    });
    await test.step("Weigh the loaded spool", async () => {
      await page.getByRole("button", { name: "Weigh" }).click();
      await dialog.getByLabel("Gross weight (g)").fill("825");
      await dialog.getByLabel("Reason").fill("After the enclosure print");
      await save.click();
      await expect(roll.getByText(/625\s*g/)).toBeVisible();
    });
    await test.step("Read the saved weight and its explanation", async () => {
      await page.reload();
      await expect(roll).toBeVisible();
      await expect(roll.getByText(/625\s*g/)).toBeVisible();
      await page.getByRole("button", { name: "History" }).click();
      await expect(dialog).toContainText("After the enclosure print");
      await expect(dialog).toContainText(/375\s*g/);
      expect(externalReads).toEqual([]);
    });
    await test.step("Show the same roll on Home", async () => {
      const { id } = await (await page.request.get("/api/v1/auth/me")).json();
      await page.goto(`/home?layout=spools-0-0-3-3&account=${id}`);
      await page.getByRole("dialog").getByRole("button", { name: "Preview" }).click();
      await page.getByRole("button", { name: "Done", exact: true }).click();
      const shelf = page.getByRole("region", { name: "Spools" });
      await expect(shelf).toContainText("Ocean PLA");
      await expect(shelf).toContainText(/625\s*g/);
    });
  });
});
