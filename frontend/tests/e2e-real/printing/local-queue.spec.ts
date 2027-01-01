/** A local queue reserves slicer demand but charges only the printer's measured extrusion. */
import { randomUUID } from "node:crypto";
import { expect, test } from "../installations/fixtures";
import {
  PRINT_GRAMS,
  addToQueue,
  drain,
  importPlate,
  job,
  openWorkshop,
  preparePrint,
  read,
  spool,
} from "./workshop";

test.describe("Local stock", () => {
  test("a completed queue attempt deducts measured filament once", async ({ site }) => {
    const shop = await openWorkshop(site, ["--print-seconds=22"]);
    const { page } = shop;
    await drain(shop, true);
    const created = await page.request.post("/api/v1/inventory/spools", {
      data: {
        operation_id: randomUUID(),
        name: "Copper PLA",
        material: "PLA",
        initial_g: 100,
        remaining_g: 100,
      },
    });
    expect(created.ok(), await created.text()).toBeTruthy();
    const { id } = await created.json();
    const plate = await importPlate(page, "local-bracket", 60);
    const dialog = await preparePrint(shop, plate);
    await dialog.getByRole("button", { name: "Spool", exact: true }).click();
    await page.getByRole("option", { name: /Copper PLA/ }).click();
    const added = await addToQueue(page, dialog);
    expect(added.status(), await added.text()).toBe(201);
    const queued = await added.json();
    expect(queued.stock_held).toBeFalsy();
    const history = () =>
      read<{ balance_g: number; reason: string }[]>(page, `inventory/spools/${id}/history`);
    expect(await history()).toHaveLength(1);
    await page.goto("/materials");
    const roll = page.getByRole("row", { name: /Copper PLA/ });
    await expect(roll).toBeVisible();
    await drain(shop, false);
    await expect(roll).toContainText(/Printing · [0-9.]+ g used/, { timeout: 60000 });
    expect(await history()).toHaveLength(1);
    await expect
      .poll(async () => (await job(shop, queued.id)).state, { timeout: 90000 })
      .toBe("completed");
    await expect.poll(history).toHaveLength(2);
    const [last] = await history();
    expect(last.balance_g).toBe(100 - Math.round(PRINT_GRAMS * 100) / 100);
    expect(last.reason).toBe(`Print #${queued.id}`);
    expect((await spool(shop)).uses).toBe(0);
    await expect(roll).toContainText(/96[.,]4/);
    await expect(roll).not.toContainText("Printing ·");
    await test.step("Replay an external usage report with one operation key", async () => {
      const headers = { "Idempotency-Key": randomUUID() };
      const path = `/api/v1/spool/${id}`;
      for (let attempt = 0; attempt < 2; attempt++) {
        const response = await page.request.put(`${path}/use`, {
          headers,
          data: { use_weight: 1 },
        });
        expect(response.ok(), await response.text()).toBeTruthy();
      }
      await expect(roll).toContainText(/95[.,]4/);
      expect(await history()).toHaveLength(3);
    });
  });
});
