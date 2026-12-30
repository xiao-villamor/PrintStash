/** A printer added as plain Klipper takes its own setup later, and keeps what it printed. */
import type { PrinterRead } from "@/types";
import { expect, test } from "../installations/fixtures";
import {
  importPlate,
  job,
  openWorkshop,
  queuePlate,
  read,
  recentRow,
  starts,
  type Workshop,
} from "./workshop";

async function chooseSetup({ page, printer }: Workshop, setup: string) {
  await page.goto(`/printers/${printer.id}?tab=settings`);
  await page.getByLabel(/^Integration/).selectOption({ label: setup });
  await page.getByRole("button", { name: "Save changes", exact: true }).click();
}

async function storedSetup({ page, printer }: Workshop) {
  return (await read<PrinterRead>(page, `printers/${printer.id}`)).provider_variant ?? null;
}

test.describe("Changing the setup of an added printer", () => {
  test("a K2 added as Klipper keeps its history once it reads its own names", async ({ site }) => {
    const shop = await openWorkshop(site, ["--profile=creality_k2", "--print-seconds=6"]);
    const { page, printer } = shop;
    const machine = page.getByRole("region", { name: "Machine" });
    const plate = await importPlate(page, "before-the-change");
    const printed = await queuePlate(shop, plate);
    await expect
      .poll(async () => (await job(shop, printed.id)).state, { timeout: 45_000 })
      .toBe("completed");
    await page.goto(`/printers/${printer.id}`);
    await expect(machine).toBeVisible();
    await expect(machine.getByText("33 °C", { exact: true })).toHaveCount(0);

    await chooseSetup(shop, "Creality K2 family");

    await expect(page.getByText("Printer settings saved", { exact: true })).toBeVisible();
    await page.goto(`/printers/${printer.id}`);
    await expect(machine.getByText("33 °C", { exact: true })).toBeVisible();
    expect(await storedSetup(shop)).toBe("creality_k2");
    expect(await job(shop, printed.id)).toMatchObject({
      state: "completed",
      remote_filename: printed.remote_filename,
    });
    await expect(await recentRow(shop, printed)).toContainText(/completed/i);
  });

  test("an unsettled start holds the setup until the operator settles it", async ({ site }) => {
    const shop = await openWorkshop(site, [
      "--print-seconds=6",
      "--start-reply=lost-after-start",
      "--no-history",
    ]);
    const { page } = shop;
    const uncertain = await queuePlate(shop, await importPlate(page, "unsettled-plate"));
    await expect
      .poll(async () => (await job(shop, uncertain.id)).error)
      .toBe("dispatch_outcome_unknown");

    await chooseSetup(shop, "Anycubic with Rinkhals");

    await expect(page.getByRole("main").getByRole("alert")).toHaveText(
      "A print start on this printer is not settled yet. Wait for it or resolve it in the queue, then change the integration.",
    );
    expect(await storedSetup(shop)).toBeNull();

    await (
      await recentRow(shop, uncertain)
    )
      .getByRole("button", { name: "Resolve print outcome" })
      .click();
    const outcome = page.getByRole("dialog", { name: "Resolve print outcome" });
    await outcome.getByRole("button", { name: "Printed", exact: true }).click();
    await expect(outcome).toHaveCount(0);
    await chooseSetup(shop, "Anycubic with Rinkhals");

    await expect(page.getByText("Printer settings saved", { exact: true })).toBeVisible();
    expect(await storedSetup(shop)).toBe("anycubic_rinkhals");
    expect(starts(shop)).toEqual([uncertain.remote_filename]);
  });
});
