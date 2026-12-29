/**
 * A start whose reply never arrives is never a second print. The printer's own history
 * settles it, and without one it stays the operator's decision.
 */
import type { PrintJobRead } from "@/types";
import { expect, test } from "../installations/fixtures";
import {
  PRINT_GRAMS,
  commands,
  enqueueUntilConsidered,
  importPlate,
  job,
  jobs,
  openWorkshop,
  printerBytes,
  printerStatus,
  printing,
  queuePlate,
  recentRow,
  reservations,
  sent,
  spool,
  trackSpools,
  type Workshop,
} from "./workshop";

async function settleAsOperator(shop: Workshop, uncertain: PrintJobRead, outcome: string) {
  const row = await recentRow(shop, uncertain);
  await expect(row).toContainText("Print outcome unknown");
  await expect(row.getByRole("button", { name: "Retry" })).toHaveCount(0);
  await row.getByRole("button", { name: "Resolve print outcome" }).click();
  const dialog = shop.page.getByRole("dialog", { name: "Resolve print outcome" });
  await expect(dialog).toContainText(
    "Check the printer before recording whether this job printed.",
  );
  await dialog.getByRole("button", { name: outcome, exact: true }).click();
  await expect(dialog).toHaveCount(0);
}

test.describe("Uncertain start", () => {
  test("the printer's history settles a reply lost after the start as one print", async ({
    site,
  }) => {
    const shop = await openWorkshop(site, ["--print-seconds=6", "--start-reply=lost-after-start"], {
      operator_release_required: true,
    });
    await trackSpools(shop);
    const plate = await importPlate(shop.page, "settled-plate");
    const next = await importPlate(shop.page, "next-plate");

    const uncertain = await queuePlate(shop, plate, { spool: true });
    await expect
      .poll(async () => (await job(shop, uncertain.id)).error)
      .toBe("dispatch_outcome_unknown");
    const file = uncertain.remote_filename;
    expect(await reservations(shop)).toEqual({ pending: { 1: 6.8 }, review: [] });

    await expect
      .poll(() => job(shop, uncertain.id), { timeout: 45_000 })
      .toMatchObject({ state: "completed", error: null, operator_gate_state: "pending" });
    await expect.poll(() => printerStatus(shop)).toBe("ready");
    const following = await enqueueUntilConsidered(shop, next);
    expect(commands(shop)).toEqual(sent(file));
    expect(await printerBytes(shop, file)).toEqual(plate.bytes);
    expect((await jobs(shop)).filter(({ state }) => state !== "queued")).toHaveLength(1);
    expect(await spool(shop)).toEqual({ used_weight: 0, uses: 0 });
    expect(await reservations(shop)).toMatchObject({ review: [uncertain.id] });

    const row = await recentRow(shop, uncertain);
    await expect(row).toContainText(/completed/i);
    await expect(row.getByRole("button", { name: "Resolve print outcome" })).toHaveCount(0);
    await row.getByRole("button", { name: "Release only", exact: true }).click();
    await expect
      .poll(() => commands(shop), { timeout: 45_000 })
      .toEqual(sent(file, following.remote_filename));
    expect(await printerBytes(shop, following.remote_filename)).toEqual(next.bytes);
    expect(await spool(shop)).toEqual({ used_weight: 0, uses: 0 });
  });

  test("a reply lost after the start leaves one print for the operator to settle", async ({
    site,
  }) => {
    const shop = await openWorkshop(
      site,
      ["--print-seconds=6", "--start-reply=lost-after-start", "--no-history"],
      { operator_release_required: true },
    );
    const { page } = shop;
    await trackSpools(shop);
    const plate = await importPlate(page, "uncertain-plate");
    const next = await importPlate(page, "next-plate");

    const uncertain = await queuePlate(shop, plate, { spool: true });
    await expect
      .poll(async () => (await job(shop, uncertain.id)).error)
      .toBe("dispatch_outcome_unknown");
    const file = uncertain.remote_filename;
    expect(await printing(shop)).toEqual({ state: "printing", filename: file });
    expect(await printerBytes(shop, file)).toEqual(plate.bytes);
    expect(await reservations(shop)).toEqual({ pending: { 1: 6.8 }, review: [] });

    await expect
      .poll(async () => (await printing(shop)).state, { timeout: 30_000 })
      .toBe("complete");
    await expect.poll(() => printerStatus(shop)).toBe("ready");
    const following = await enqueueUntilConsidered(shop, next);
    expect(commands(shop)).toEqual(sent(file));

    await settleAsOperator(shop, uncertain, "Printed");
    await expect
      .poll(() => job(shop, uncertain.id))
      .toMatchObject({ state: "completed", error: null, operator_gate_state: "pending" });
    await enqueueUntilConsidered(shop, next);
    expect(commands(shop)).toEqual(sent(file));

    const settled = await recentRow(shop, uncertain);
    await expect(settled).toContainText(/completed/i);
    expect(await spool(shop)).toEqual({ used_weight: 0, uses: 0 });
    expect(await reservations(shop)).toMatchObject({ review: [uncertain.id] });
    await page.getByRole("button", { name: "Review stock", exact: true }).click();
    const stock = page.getByRole("dialog", { name: "Review stock", exact: true });
    await stock.getByRole("button", { name: "Review accounting" }).click();
    await stock.getByLabel("Spool 1").selectOption({ label: "Adjusted in Spoolman" });
    await stock.getByRole("button", { name: "Save accounting" }).click();
    await expect.poll(() => reservations(shop)).toMatchObject({ review: [] });
    expect(await spool(shop)).toEqual({ used_weight: 0, uses: 0 });

    const row = await recentRow(shop, uncertain);
    await row.getByRole("button", { name: "Release only", exact: true }).click();
    await expect
      .poll(() => commands(shop), { timeout: 45_000 })
      .toEqual(sent(file, following.remote_filename));
    expect(await printerBytes(shop, following.remote_filename)).toEqual(next.bytes);
  });

  test("a start that never happened prints exactly once when the operator retries", async ({
    site,
  }) => {
    const shop = await openWorkshop(site, ["--print-seconds=3", "--start-reply=lost-before-start"]);
    await trackSpools(shop);
    const plate = await importPlate(shop.page, "never-started");

    const uncertain = await queuePlate(shop, plate, { spool: true });
    await expect
      .poll(async () => (await job(shop, uncertain.id)).error)
      .toBe("dispatch_outcome_unknown");
    const file = uncertain.remote_filename;
    expect((await printing(shop)).state).toBe("standby");
    expect(await jobs(shop)).toMatchObject([{ id: uncertain.id, started_at: null }]);

    await enqueueUntilConsidered(shop, await importPlate(shop.page, "blocked-meanwhile")).then(
      ({ id }) => shop.page.request.delete(`/api/v1/fleet/queue/${id}`),
    );
    expect(commands(shop)).toEqual(sent(file));

    await settleAsOperator(shop, uncertain, "Did not print");
    await expect
      .poll(() => job(shop, uncertain.id))
      .toMatchObject({
        state: "failed",
        error: "operator_confirmed_not_printed",
        retryable: true,
      });
    expect(await reservations(shop)).toEqual({ pending: {}, review: [] });
    expect(commands(shop)).toEqual(sent(file));

    const row = await recentRow(shop, uncertain);
    await row.getByRole("button", { name: "Retry", exact: true }).click();
    await expect
      .poll(async () => (await job(shop, uncertain.id)).state, { timeout: 45_000 })
      .toBe("completed");
    await expect.poll(async () => (await spool(shop)).uses).toBe(1);

    expect(commands(shop)).toEqual(sent(file, file));
    expect(await printerBytes(shop, file)).toEqual(plate.bytes);
    expect((await spool(shop)).used_weight).toBeCloseTo(PRINT_GRAMS, 2);
    await expect(await recentRow(shop, uncertain)).toContainText(/completed/i);
    expect((await jobs(shop)).filter((entry) => entry.state === "completed")).toHaveLength(1);
  });
});
