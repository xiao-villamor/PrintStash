/**
 * Restoring yesterday's queue must never start a print that nobody asked for today.
 * An idle dispatcher looks at the queue every 30 seconds, so silence is observed for longer.
 */
import { setTimeout as delay } from "node:timers/promises";
import type { PrinterRead, PrintJobRead } from "@/types";
import { ingestModelFixture } from "../util";
import { expect, SOURCE_ADMIN, TARGET_ADMIN, test } from "./fixtures";
import { downloadNewBackup, restoreFromSettings, uploadBackup } from "./library";
import { reserveEmulator, type Emulator } from "./printer";
import type { Page } from "../helpers";

const OBSERVATION_MS = 40_000;

async function queued(page: Page): Promise<PrintJobRead[]> {
  const response = await page.request.get("/api/v1/fleet/queue");
  expect(response.status()).toBe(200);
  return response.json();
}

async function savePrinter(page: Page, printerId: number) {
  const url = `/api/v1/printers/${printerId}`;
  const current: PrinterRead = await (await page.request.get(url)).json();
  const saved = await page.request.patch(url, {
    headers: {
      "If-Match": `"printer-${printerId}-e${current.edit_epoch}-v${current.edit_version}"`,
    },
    data: { notes: "Checked after the restore" },
  });
  expect(saved.status(), await saved.text()).toBe(200);
}

async function expectSilence(page: Page, printerId: number, emulator: Emulator, when: string) {
  await expect
    .poll(
      async () => {
        const response = await page.request.get(`/api/v1/printers/${printerId}`);
        const { status }: PrinterRead = await response.json();
        return status;
      },
      { message: `the printer is ready ${when}`, timeout: 45_000 },
    )
    .toBe("ready");
  const until = Date.now() + OBSERVATION_MS;
  while (Date.now() < until && emulator.commands().length === 0) await delay(500);
  expect(emulator.commands(), when).toEqual([]);
}

test.describe("a print queued before the backup", () => {
  test("sends nothing to the printer until an operator releases it", async ({ site }) => {
    test.setTimeout(240_000);
    const name = "queued-model";
    const printer = await reserveEmulator(site.home);
    const source = await site.install("source", SOURCE_ADMIN);
    const sourcePage = await site.signIn(source, SOURCE_ADMIN);
    const accepted = await ingestModelFixture(sourcePage, name, "gcode");
    const { file_id }: { file_id: number } = await (
      await sourcePage.request.get(`/api/v1/jobs/${accepted.job_id}`)
    ).json();
    const registered = await sourcePage.request.post("/api/v1/printers", {
      data: { name: "Workshop printer", provider: "moonraker", moonraker_url: printer.url },
    });
    expect(registered.status()).toBe(201);
    const { id: printer_id }: PrinterRead = await registered.json();
    const requested = await sourcePage.request.post("/api/v1/fleet/queue", {
      data: { file_id, printer_id, compatibility_policy: "allow_mismatch" },
    });
    expect(requested.ok(), await requested.text()).toBe(true);
    const job: PrintJobRead = await requested.json();
    expect(job.state).toBe("queued");
    const archive = await downloadNewBackup(sourcePage);
    expect(await queued(sourcePage)).toMatchObject([{ id: job.id, state: "queued" }]);
    await source.stop();

    const emulator = await printer.switchOn();
    try {
      const target = await site.install("target", TARGET_ADMIN);
      const targetPage = await site.signIn(target, TARGET_ADMIN);
      const uploaded = await uploadBackup(targetPage, archive);
      expect(uploaded.status()).toBe(201);
      await restoreFromSettings(targetPage, (await uploaded.json()).backup_id);
      const swapped = await site.signIn(target, SOURCE_ADMIN);
      await savePrinter(swapped, printer_id);
      await expectSilence(swapped, printer_id, emulator, "before the restart");
      await site.restart(target);

      const restored = await site.signIn(target, SOURCE_ADMIN);
      await expectSilence(restored, printer_id, emulator, "after the restart");
      expect(await queued(restored)).toMatchObject([
        { id: job.id, state: "queued", file_id, printer_id },
      ]);

      await restored.goto("/printers");
      await restored.getByRole("tab", { name: "Queue", exact: true }).click();
      await restored.getByRole("button", { name: /^release/i }).click();
      const confirm = restored.getByRole("dialog").getByRole("button", { name: /^release/i });
      await expect(async () => {
        if (await confirm.isVisible()) await confirm.click();
        expect(emulator.commands().map((command) => command.split("?")[0])).toEqual([
          "POST /server/files/upload",
          "POST /printer/print/start",
        ]);
      }).toPass({ timeout: 45_000 });
    } finally {
      await emulator.stop();
    }
  });
});
