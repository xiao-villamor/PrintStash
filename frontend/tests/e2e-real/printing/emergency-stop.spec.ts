/** An operator's emergency stop reaches the printer, or tells them that it did not. */
import { resume, stop } from "../harness/installation";
import { expect, test } from "../installations/fixtures";
import { commands, enqueue, importPlate, openWorkshop, printing } from "./workshop";

const HALT = "POST /printer/emergency_stop";

test.describe("Emergency stop", () => {
  test("confirmed without a connection says so until it is sent", async ({ site }, info) => {
    const shop = await openWorkshop(site, ["--print-seconds=600"]);
    const { page, installation, printer } = shop;
    await enqueue(shop, await importPlate(page, "running-plate"));
    await expect
      .poll(async () => (await printing(shop)).state, { timeout: 60_000 })
      .toBe("printing");
    await page.goto(`/printers/${printer.id}`);
    const pause = page.getByRole("button", { name: "Pause", exact: true });
    const halt = page.getByRole("button", { name: "Emergency stop", exact: true });
    await expect(pause).toBeEnabled();

    await page.context().setOffline(true);
    await expect(pause).toHaveCount(0);
    await expect(page.getByText("Waiting for live printer status.").first()).toBeVisible();
    await expect(halt).toBeEnabled();
    await page.screenshot({ path: info.outputPath("stale-state.png") });
    await page.context().setOffline(false);
    await expect(pause).toBeEnabled({ timeout: 45_000 });

    await halt.click();
    const question = page.getByRole("dialog", { name: "Emergency stop printer?" });
    await stop(installation.home, ["backend"]);
    await question.getByRole("button", { name: "Emergency stop", exact: true }).click();
    const failure = question.getByRole("alert");
    await expect(failure).toContainText("Emergency stop not confirmed.");
    await page.screenshot({ path: info.outputPath("stop-not-confirmed.png") });

    await resume(installation.home, ["backend"]);
    await expect(pause).toBeAttached({ timeout: 45_000 });
    await expect(failure).toBeVisible();
    expect(commands(shop)).not.toContain(HALT);

    await question.getByRole("button", { name: "Retry", exact: true }).click();
    await expect(page.getByText("Emergency stop command sent")).toBeVisible();
    await expect(question).toHaveCount(0);
    expect(commands(shop).filter((line) => line === HALT)).toHaveLength(1);
  });
});
