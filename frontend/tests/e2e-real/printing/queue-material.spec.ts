/** A queue with material short for one plate prints in order and charges each spool once per print. */
import type { PrintJobRead } from "@/types";
import { expect, test } from "../installations/fixtures";
import {
  PRINT_GRAMS,
  addToQueue,
  chooseSpool,
  commands,
  drain,
  importPlate,
  job,
  jobs,
  openWorkshop,
  preparePrint,
  read,
  recentRow,
  sent,
  spool,
  trackSpools,
  type Workshop,
} from "./workshop";

const spools = async (shop: Workshop) => ({ 1: await spool(shop, 1), 2: await spool(shop, 2) });

test.describe("queue material", () => {
  test("a queue short of material for one plate prints the rest first", async ({ site }) => {
    const shop = await openWorkshop(site, [
      "--print-seconds=3",
      "--spool-grams=100",
      "--spool-grams=200",
    ]);
    const { page } = shop;
    await trackSpools(shop);
    await drain(shop, true);
    const queued = [];
    for (const [name, grams, short] of [
      ["opening-plate", 40, false],
      ["hungry-plate", 90, true],
      ["closing-plate", 20, false],
    ] as const) {
      const plate = await importPlate(page, name, grams);
      const dialog = await preparePrint(shop, plate);
      await chooseSpool(page, dialog, 1);
      if (short) await expect(dialog).toContainText(/30\s*g short/);
      const added = await addToQueue(page, dialog);
      expect(added.status(), await added.text()).toBe(201);
      queued.push(await added.json());
      expect(queued.at(-1).state).toBe("queued");
      expect(Boolean(queued.at(-1).stock_held)).toBe(short);
    }
    const [opening, hungry, closing] = queued;

    await drain(shop, false);
    await expect
      .poll(async () => (await job(shop, closing.id)).state, { timeout: 90_000 })
      .toBe("completed");
    expect(commands(shop)).toEqual(sent(opening.remote_filename, closing.remote_filename));
    const fleet = await read<PrintJobRead[]>(page, "fleet/queue");
    expect(fleet.filter((entry) => entry.state === "queued")).toMatchObject([
      { id: hungry.id, state: "queued", stock_held: true },
    ]);
    await expect.poll(() => spools(shop)).toMatchObject({ 1: { uses: 2 }, 2: { uses: 0 } });

    await page.goto("/printers?tab=queue");
    await page.getByRole("button", { name: "Review stock", exact: true }).click();
    const review = page.getByRole("dialog", { name: "Review stock", exact: true });
    await review
      .getByRole("button", { name: `Review job #${hungry.id}` })
      .first()
      .click();
    await review.getByRole("button", { name: "Reselect spools" }).click();
    await review.getByRole("button", { name: "Spool for the whole print" }).click();
    await page.getByRole("option", { name: /^#2 · Mock PLA Black/ }).click();
    await review.getByRole("button", { name: "Save replacement" }).click();
    await expect(review.getByRole("button", { name: "Save replacement" })).toHaveCount(0);
    expect(commands(shop)).toHaveLength(4);
    await page.reload();
    await page.getByRole("button", { name: "Review stock", exact: true }).click();
    await review
      .getByRole("button", { name: `Review job #${hungry.id}` })
      .first()
      .click();
    await review.getByRole("button", { name: "Release hold" }).click();
    await page
      .getByRole("dialog", { name: "Release hold?", exact: true })
      .getByRole("button", { name: "Release hold" })
      .click();

    await expect
      .poll(async () => (await job(shop, hungry.id)).state, { timeout: 60_000 })
      .toBe("completed");
    expect(commands(shop)).toEqual(
      sent(opening.remote_filename, closing.remote_filename, hungry.remote_filename),
    );
    await expect.poll(() => spools(shop)).toMatchObject({ 1: { uses: 2 }, 2: { uses: 1 } });
    const { 1: shared, 2: replacement } = await spools(shop);
    expect(shared.used_weight).toBeCloseTo(2 * PRINT_GRAMS, 1);
    expect(replacement.used_weight).toBeCloseTo(PRINT_GRAMS, 2);
    await expect(await recentRow(shop, hungry)).toContainText(/completed/i);
    expect(await jobs(shop)).toHaveLength(3);
  });

  test("the queue explains material conflicts or group maintenance before dispatch", async ({
    site,
  }, info) => {
    const shop = await openWorkshop(site, ["--print-seconds=3"], { group: "Rack" });
    const { page, printer } = shop;
    const evidence = (name: string) => page.screenshot({ path: info.outputPath(`${name}.png`) });
    async function load(material_type: string) {
      const saved = await page.request.put(`/api/v1/printers/${printer.id}/material-state/manual`, {
        data: { slots: [{ slot_key: "slot0", label: "Spool", state: "loaded", material_type }] },
      });
      expect(saved.status(), await saved.text()).toBe(200);
    }
    await load("PETG");
    const plate = await importPlate(page, "pla-plate", 6.8, "; filament_type = PLA");
    const advice = page.getByText(/^The selected G-code material or nozzle does not match/);

    const dialog = await preparePrint(shop, plate);
    await expect(advice).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Add to queue", exact: true })).toBeEnabled();
    expect(await jobs(shop)).toEqual([]);
    await advice.scrollIntoViewIfNeeded();
    await evidence("model-dialog-advice");
    await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();
    await expect(
      page.getByRole("dialog", { name: "Print with a known material mismatch?" }),
    ).toBeVisible();
    expect(await jobs(shop)).toEqual([]);

    const now = Date.now();
    const hour = 3_600_000;
    const planned = await page.request.post(
      `/api/v1/fleet/printers/${printer.id}/maintenance-windows`,
      {
        data: {
          starts_at: new Date(now - hour).toISOString(),
          ends_at: new Date(now + 2 * hour).toISOString(),
        },
      },
    );
    expect(planned.status(), await planned.text()).toBe(201);
    const fitting = await importPlate(page, "petg-plate", 6.8, "; filament_type = PETG");
    const queued = await page.request.post("/api/v1/fleet/queue", {
      data: { file_id: fitting.fileId, strategy: "least_busy", target_group: "Rack" },
    });
    expect(queued.status(), await queued.text()).toBe(201);
    expect((await queued.json()).printer_id).toBeNull();

    await page.goto("/printers?tab=queue");
    const list = page.getByRole("region", { name: "Queued print jobs" });
    await expect(list.getByText("Waiting for Rack", { exact: true })).toBeVisible();
    await expect(list.getByText(/^Maintenance until /)).toBeVisible();
    await evidence("group-maintenance");

    await load("PLA");
    await list.getByRole("button", { name: "Edit petg-plate", exact: true }).click();
    const edit = page.getByRole("dialog", { name: "Edit queue job", exact: true });
    await edit.getByLabel("Routing").selectOption("manual");
    await edit.getByLabel("Printer", { exact: true }).selectOption(String(printer.id));
    await expect(edit.getByText(/^The selected G-code material or nozzle/)).toBeVisible();
    await evidence("queue-edit-advice");
    expect(commands(shop)).toEqual([]);
  });
});
