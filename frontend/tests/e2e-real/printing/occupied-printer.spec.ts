/** A print that is paused or running is never replaced by another start. */
import { expect, test } from "../installations/fixtures";
import {
  commands,
  enqueueUntilConsidered,
  importPlate,
  job,
  openWorkshop,
  printerBytes,
  printerStatus,
  printing,
  queuePlate,
  sent,
  starts,
  type Plate,
  type Workshop,
} from "./workshop";

const OCCUPIED =
  "Printing or paused: Bench printer. Send without starting, or add the job to the queue to print it afterwards.";
const REFUSED =
  "This printer already has a print in progress or paused. Finish or cancel it before starting another.";

async function pressOnPrinter({ installation }: Workshop, action: "pause" | "resume") {
  const answer = await fetch(`${installation.emulator}/printer/print/${action}`, {
    method: "POST",
  });
  expect(answer.status, action).toBe(200);
}

async function openSend({ page }: Workshop, plate: Plate) {
  await page.goto(`/models/${plate.modelId}`);
  await page.getByRole("tab", { name: /^Print/ }).click();
  await page.getByRole("button", { name: "Prepare print", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
  await expect(dialog.getByRole("button", { name: "Destination" })).toContainText("Bench printer");
  return dialog;
}

test.describe("Occupied printer", () => {
  test("a paused print outlives every other start while the queue waits for it", async ({
    site,
  }, testInfo) => {
    const shop = await openWorkshop(site, ["--print-seconds=8"]);
    const { page, printer } = shop;
    const plate = await importPlate(page, "paused-plate");
    const other = await importPlate(page, "other-plate");
    const first = await queuePlate(shop, plate);
    await expect.poll(async () => (await printing(shop)).state).toBe("printing");
    await pressOnPrinter(shop, "pause");
    await expect.poll(() => printerStatus(shop)).toBe("paused");
    const held = { state: "paused", filename: first.remote_filename };

    const dialog = await openSend(shop, other);
    const start = dialog.getByRole("checkbox", { name: "Start print immediately" });
    await expect(start).toBeDisabled();
    await expect(dialog.getByText(OCCUPIED)).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("send-start-not-offered.png") });

    await page.goto(`/printers/${printer.id}?tab=files`);
    await page.getByRole("button", { name: "Sync printer files" }).click();
    const inspector = page.getByRole("complementary", { name: "Selected file" });
    await expect(inspector.getByRole("button", { name: "Start", exact: true })).toBeDisabled();
    await expect(
      inspector.getByText(
        "A print is paused on this printer. Finish or cancel it before starting another.",
      ),
    ).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("files-start-not-offered.png") });

    const refused = await page.request.post(`/api/v1/printers/${printer.id}/start`, {
      data: { remote_filename: first.remote_filename },
    });
    expect([refused.status(), await refused.json()]).toMatchObject([
      409,
      { detail: "printer_busy" },
    ]);

    const waiting = await enqueueUntilConsidered(shop, other);
    expect(await job(shop, waiting.id)).toMatchObject({ state: "queued", error: null });
    expect(await printing(shop)).toEqual(held);
    expect(starts(shop)).toEqual([first.remote_filename]);

    await pressOnPrinter(shop, "resume");
    await expect
      .poll(() => starts(shop), { timeout: 90_000 })
      .toEqual([first.remote_filename, waiting.remote_filename]);
    expect(await job(shop, first.id)).toMatchObject({ state: "completed" });
    expect(await printerBytes(shop, waiting.remote_filename)).toEqual(other.bytes);
  });

  test("a start chosen before the print began is refused in plain words", async ({
    site,
  }, testInfo) => {
    const shop = await openWorkshop(site, ["--print-seconds=60"]);
    const { page } = shop;
    const plate = await importPlate(page, "running-plate");
    const other = await importPlate(page, "late-plate");
    const idle = await page.request.get("/api/v1/printers");
    const body = await idle.text();
    await page.route("**/api/v1/printers", (route) =>
      route.fulfill({ contentType: "application/json", body }),
    );
    const dialog = await openSend(shop, other);
    await dialog.getByRole("checkbox", { name: "Start print immediately" }).check();

    const first = await enqueueUntilConsidered(shop, plate);
    await expect.poll(async () => (await printing(shop)).state).toBe("printing");
    await dialog.getByRole("button", { name: "Send & start print", exact: true }).click();

    await expect(dialog.getByText(REFUSED)).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("send-refused.png") });
    expect(await printing(shop)).toEqual({ state: "printing", filename: first.remote_filename });
    expect(commands(shop)).toEqual(sent(first.remote_filename));
  });
});
