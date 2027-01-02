/** A local queue reserves slicer demand but charges only the printer's measured extrusion. */
import { randomUUID } from "node:crypto";
import { expect, test } from "../installations/fixtures";
import {
  PRINT_GRAMS,
  addToQueue,
  drain,
  enqueue,
  recentRow,
  reservations,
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
  test("a measured review settles a roll weighed during a print", async ({ site }) => {
    const shop = await openWorkshop(site, ["--print-seconds=20"]);
    const { page } = shop;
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
    const { id, revision } = await created.json();
    const [selected] = await read<{ selection_target: string }[]>(page, "spoolman/spools");
    const plate = await importPlate(page, "review-local", 20);
    const queued = await enqueue(shop, plate, {
      spool_id: id,
      spool_selection_target: selected.selection_target,
    });
    await expect
      .poll(async () => (await job(shop, queued.id)).state, { timeout: 60000 })
      .toBe("printing");
    const weighed = await page.request.post(`/api/v1/inventory/spools/${id}/weigh`, {
      data: {
        revision,
        operation_id: randomUUID(),
        kind: "net",
        grams: 99,
        reason: "Scale correction",
      },
    });
    expect(weighed.ok(), await weighed.text()).toBeTruthy();
    await expect
      .poll(async () => (await reservations(shop)).review, { timeout: 60000 })
      .toEqual([queued.id]);
    await recentRow(shop, queued);
    await page.getByRole("button", { name: "Review stock", exact: true }).click();
    const stock = page.getByRole("dialog", { name: "Review stock", exact: true });
    await stock.getByRole("button", { name: "Review accounting" }).click();
    await stock.getByLabel(`Spool ${id}`).selectOption("deduct");
    await stock.getByRole("textbox", { name: /Copper PLA/ }).fill("2.5");
    await stock.getByRole("button", { name: "Save accounting" }).click();
    await expect.poll(async () => (await reservations(shop)).review).toEqual([]);
    const [last] = await read<{ balance_g: number }[]>(page, `inventory/spools/${id}/history`);
    expect(last.balance_g).toBe(96.5);
  });
});
