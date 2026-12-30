/** The label on a printer takes the person at the machine to a screen that lets the queue go on. */
import { devices } from "@playwright/test";
import { expect, test } from "../installations/fixtures";
import {
  commands,
  enqueue,
  importPlate,
  job,
  openWorkshop,
  OPERATOR,
  sent,
  starts,
} from "./workshop";

const PHONE = { ...devices["Pixel 7"], viewport: { width: 390, height: 844 } };

test.describe("Bed label", () => {
  test("a signed-out phone lets the next print start from the label", async ({
    site,
    browser,
  }, testInfo) => {
    const shop = await openWorkshop(site, ["--print-seconds=4"], {
      operator_release_required: true,
    });
    const { page, printer, installation } = shop;
    const first = await enqueue(shop, await importPlate(page, "first-plate"));
    await expect.poll(async () => (await job(shop, first.id)).state).toBe("completed");
    const second = await enqueue(shop, await importPlate(page, "second-plate"));

    await page.goto(`/printers/${printer.id}?tab=settings`);
    await page.getByRole("button", { name: "Bed label", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Bed label", exact: true });
    const url = `${installation.origin}/printers/${printer.id}/bed`;
    await expect(dialog.getByText(url, { exact: true })).toBeVisible();

    const context = await browser.newContext({ ...PHONE, serviceWorkers: "block" });
    try {
      const phone = await context.newPage();
      await phone.goto(url);
      await phone.getByLabel("Username").fill(OPERATOR.username);
      await phone.getByLabel("Password", { exact: true }).fill(OPERATOR.password);
      await phone.getByRole("button", { name: "Sign in", exact: true }).click();
      await expect(phone).toHaveURL(url);
      await expect(phone.getByRole("heading", { name: printer.name })).toBeVisible();
      await expect(phone.getByText("first-plate")).toBeVisible();
      await expect(phone.getByText("Starts once the bed is confirmed.")).toBeVisible();
      await phone.screenshot({ path: testInfo.outputPath("waiting.png") });
      expect(starts(shop)).toEqual([first.remote_filename]);

      await phone.getByRole("button", { name: "The bed is clear", exact: true }).click();

      await expect(phone.getByText("Bed confirmed", { exact: true })).toBeVisible();
      await expect(phone.getByRole("button", { name: "The bed is clear" })).toHaveCount(0);
      await expect
        .poll(() => commands(shop), { timeout: 45_000 })
        .toEqual(sent(first.remote_filename, second.remote_filename));
      await phone.screenshot({ path: testInfo.outputPath("confirmed.png") });
    } finally {
      await context.close();
    }
  });
});
