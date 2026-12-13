/**
 * An emulated printer's measured consumption reaches Spoolman once even when
 * the provider's acknowledgement is lost. Settings records only the operator's
 * reconciliation and reads it back after reload.
 */
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { PrintJobRead, SpoolmanStatus } from "@/types";
import type { SpoolmanConsumptionPage, SpoolmanConsumptionReceipt } from "@/types/spoolman";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { authBundleFor, authedContext, expect, test } from "./helpers";
import { collapseNavigationSidebar, ingestModelFixture } from "./util";

const spoolman = "/api/v1/spoolman";
const receipts = `${spoolman}/consumption-receipts`;
const settings = "/settings?section=spoolman";

async function startConsumptionEmulator() {
  const cwd = fileURLToPath(new URL("../../../backend/", import.meta.url));
  const localPython = fileURLToPath(new URL("../../../backend/.venv/bin/python", import.meta.url));
  const command = existsSync(localPython) ? localPython : "uv";
  const prefix = command === "uv" ? ["run", "--no-sync", "python"] : [];
  const emulation = spawn(
    command,
    [
      ...prefix,
      "-m",
      "tests.fakes.mock_printer",
      "--host",
      "127.0.0.1",
      "--port",
      "0",
      "--print-seconds",
      "6",
      "--total-mm",
      "1200",
      "--no-native-spoolman",
      "--moonraker-instance-id",
      randomUUID().replaceAll("-", ""),
      "--announce-history-start",
      "--uncertain-spoolman-use",
    ],
    { cwd, stdio: ["ignore", "pipe", "pipe"] },
  );
  const closed = new Promise<void>((resolve) => emulation.once("close", () => resolve()));
  let output = "";
  let startupError: Error | undefined;
  emulation.once("error", (error) => {
    startupError = error;
  });
  emulation.stdout.on("data", (chunk: Buffer) => {
    output = (output + chunk.toString()).slice(-8192);
  });
  emulation.stderr.on("data", (chunk: Buffer) => {
    output = (output + chunk.toString()).slice(-8192);
  });

  async function stop() {
    emulation.kill("SIGTERM");
    const force = setTimeout(() => emulation.kill("SIGKILL"), 3000);
    try {
      await closed;
    } finally {
      clearTimeout(force);
    }
  }

  try {
    await expect
      .poll(() => startupError?.message ?? output, {
        message: "Start the isolated Moonraker/Spoolman emulator",
        timeout: 15_000,
      })
      .toMatch(/Uvicorn running on http:\/\/127\.0\.0\.1:\d+/);
    const origin = output.match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
    if (!origin) throw new Error("Missing emulator loopback address");
    return { origin, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

test.describe("Spoolman consumption", () => {
  test("reconciles an unacknowledged deduction without a second debit", async ({
    page,
    request,
  }) => {
    const emulator = await startConsumptionEmulator();
    const name = `Spoolman consumption ${Date.now()}`;
    const filename = `${name}.gcode`;
    let printerId: number | undefined;
    let modelId: number | undefined;
    let original: SpoolmanStatus | undefined;

    async function readSpool() {
      const response = await request.get(`${emulator.origin}/spoolman/api/v1/spool/1`);
      expect(response.status(), await response.text()).toBe(200);
      return response.json();
    }

    try {
      expect(await readSpool()).toMatchObject({ remaining_weight: 1000, used_weight: 0 });
      const config = await page.request.get(spoolman);
      expect(config.status()).toBe(200);
      original = await config.json();
      const connected = await page.request.put(spoolman, {
        headers: { "If-Match": config.headers().etag ?? "" },
        data: { enabled: true, base_url: `${emulator.origin}/spoolman`, write_enabled: false },
      });
      expect(connected.status(), await connected.text()).toBe(200);
      await page.goto(settings);
      await collapseNavigationSidebar(page);
      await page.getByRole("switch", { name: "Write consumption back to Spoolman" }).click();
      const consent = page.getByRole("dialog", { name: "Enable consumption write-back?" });
      await consent.getByRole("button", { name: "Enable write-back" }).click();
      await expect(
        page.getByRole("switch", { name: "Write consumption back to Spoolman" }),
      ).toBeChecked();

      const printer = await page.request.post("/api/v1/printers", {
        data: { name, provider: "moonraker", moonraker_url: emulator.origin },
      });
      expect(printer.status(), await printer.text()).toBe(201);
      const registered: { id: number } = await printer.json();
      printerId = registered.id;
      const printerUrl = `/printers/${printerId}?tab=materials`;
      await page.goto(printerUrl);
      await collapseNavigationSidebar(page);
      await expect
        .poll(
          async () => {
            const status = await page.request.get(`/api/v1/printers/${printerId}`);
            return (await status.json()).status;
          },
          { timeout: 30_000 },
        )
        .toBe("ready");
      await page.getByRole("button", { name: "Check ownership" }).click();
      await expect(page.getByText(/Eligible for PrintStash write-back/)).toBeVisible();

      await ingestModelFixture(page, name, "gcode");
      const models = await page.request.get("/api/v1/models/page", {
        params: { sort: "date-desc", limit: 18 },
      });
      expect(models.status()).toBe(200);
      const library: { items: { id: number; name: string }[] } = await models.json();
      const model = library.items.find((row) => row.name === name);
      if (!model) throw new Error("Missing the imported model");
      modelId = model.id;
      const detail = await page.request.get(`/api/v1/models/${modelId}`);
      expect(detail.status()).toBe(200);
      const revision: { files: { id: number; original_filename: string }[] } = await detail.json();
      const file = revision.files.find((row) => row.original_filename === filename);
      if (!file) throw new Error("Missing the imported G-code");
      const inventory = await page.request.get(`${spoolman}/spools`);
      expect(inventory.status()).toBe(200);
      const spools: { id: number; selection_target?: string }[] = await inventory.json();
      const target = spools.find((row) => row.id === 1)?.selection_target;
      if (!target) throw new Error("Missing the authorized Spoolman selection target");
      const plan = {
        printer_id: printerId,
        file_id: file.id,
        spool_plan: [{ spool_id: 1, spool_filament_id: 1 }],
        spool_selection_target: target,
      };
      async function forecast() {
        const response = await page.request.post(`${spoolman}/reservations/preview`, {
          data: { ...plan, mode: "queue" },
        });
        expect(response.status(), await response.text()).toBe(200);
        return response.json();
      }
      // Ingest and estimate publication are separate jobs. This exercise needs a
      // dispatchable print so the emulator can lose its deduction acknowledgement.
      await expect.poll(forecast, { timeout: 30_000 }).toMatchObject({
        state: "fits",
        rolls: [{ demand_g: "6.8", stock: { free_g: "1000" } }],
      });
      const queued = await page.request.post("/api/v1/fleet/queue", { data: plan });
      expect(queued.status(), await queued.text()).toBe(201);
      const attempt: PrintJobRead = await queued.json();
      expect(attempt.stock_held).toBeFalsy();
      const receiptList = `${receipts}?printer_id=${printerId}`;
      async function activeReceipt() {
        const response = await page.request.get(receiptList);
        expect(response.status(), await response.text()).toBe(200);
        const list: SpoolmanConsumptionPage = await response.json();
        return list.items.find((row) => row.print_job_id === attempt.id);
      }

      await expect.poll(activeReceipt, { timeout: 45_000 }).toMatchObject({
        state: "needs_review",
        reason: "dispatch_outcome_unknown",
        effect: "possible",
        grams: 3.58,
      });
      expect(await readSpool()).toMatchObject({ remaining_weight: 996.42, used_weight: 3.58 });
      // The persisted claim is initially still in flight. Allow its deadline to
      // pass normally before the UI can record an operator's decision.
      await expect.poll(activeReceipt, { timeout: 40_000 }).toMatchObject({ can_reconcile: true });
      const pending = await activeReceipt();
      if (!pending) throw new Error("Missing consumption receipt");
      expect(await forecast()).toMatchObject({
        reason: "accounting_pending",
        rolls: [{ stock: { free_g: null } }],
      });

      await page.goto(settings);
      await collapseNavigationSidebar(page);
      const toggle = page.getByRole("switch", { name: "Enable Spoolman integration" });
      await toggle.click();
      await expect(toggle).not.toBeChecked();

      const group = page.getByRole("group", { name: "Consumption to review" });
      const review = group.getByRole("button", { name: `Review print #${attempt.id}` });
      await review.focus();
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog", { name: "Review filament consumption" });
      await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
      await expect(dialog.getByText(/Spoolman may have applied the deduction/)).toBeVisible();
      await dialog.getByRole("radio", { name: "Already accounted for" }).check();
      await dialog.getByRole("button", { name: "Record resolution" }).click();
      const outcome = group.getByRole("status").filter({ hasText: "Resolution recorded:" });
      await expect(outcome).toHaveText("Resolution recorded: Already accounted for");
      await expect(outcome).toBeFocused();

      await page.reload();
      await collapseNavigationSidebar(page);
      await group.getByRole("combobox", { name: "Receipt filter" }).selectOption("all");
      await expect(
        group.getByRole("listitem").filter({ hasText: name }).getByText("Already accounted for"),
      ).toBeVisible();
      const persisted: SpoolmanConsumptionReceipt = await (
        await page.request.get(`${receipts}/${pending.id}`)
      ).json();
      expect(persisted).toMatchObject({ state: "reconciled", resolution: "already_accounted" });
      expect(await readSpool()).toMatchObject({ remaining_weight: 996.42, used_weight: 3.58 });
      // Reconciliation is local even while disabled. Only an enabled connection
      // can supply the fresh balance that clears the reservation.
      await expect(toggle).not.toBeChecked();
      const resumed = page.waitForResponse(
        (response) => response.url().endsWith(spoolman) && response.request().method() === "PUT",
      );
      await toggle.click();
      expect((await resumed).status()).toBe(200);
      await expect(toggle).toBeChecked();
      expect(await forecast()).toMatchObject({
        state: "fits",
        rolls: [{ stock: { observed_g: "996.42", pending_g: "0", free_g: "996.42" } }],
      });
    } finally {
      try {
        if (original) {
          const current = await page.request.get(spoolman);
          await page.request.put(spoolman, {
            headers: { "If-Match": current.headers().etag ?? "" },
            data: {
              enabled: original.enabled,
              base_url: original.base_url ?? "",
              write_enabled: original.write_enabled,
            },
          });
        }
        if (printerId !== undefined) await page.request.delete(`/api/v1/printers/${printerId}`);
        if (modelId !== undefined) await page.request.delete(`/api/v1/models/${modelId}`);
      } finally {
        await emulator.stop();
      }
    }
  });

  test("denies consumption operations to users with only a shared printer grant", async ({
    baseURL,
    browser,
    page,
    request,
  }) => {
    const username = `spoolman-reader-${Date.now()}`;
    const password = "TestOnlyPrinterGrant123";
    let printerId: number | undefined;
    let memberId: number | undefined;
    if (!baseURL) throw new Error("Expected the local Playwright frontend");
    try {
      const created = await page.request.post("/api/v1/admin/users", {
        data: { username, password },
      });
      expect(created.status()).toBe(201);
      const member: { id: number } = await created.json();
      memberId = member.id;
      const registered = await page.request.post("/api/v1/printers", {
        data: { name: username, provider: "moonraker", moonraker_url: "http://127.0.0.1:13" },
      });
      expect(registered.status()).toBe(201);
      const printer: { id: number } = await registered.json();
      printerId = printer.id;
      const granted = await page.request.put(
        `/api/v1/printers/${printerId}/permissions/${memberId}`,
        {
          data: { role: "admin" },
        },
      );
      expect(granted.status()).toBe(200);
      const viewer = await authedContext(browser, await authBundleFor(username, password));
      try {
        await viewer.page.setViewportSize(DESKTOP_CHROMIUM.viewport);
        await viewer.page.goto(new URL(`/printers/${printerId}?tab=materials`, baseURL).toString());
        await collapseNavigationSidebar(viewer.page);
        await expect(viewer.page.getByRole("region", { name: "Materials & tools" })).toBeVisible();
        await expect(viewer.page.getByRole("button", { name: "Check ownership" })).toHaveCount(0);
        const origin = new URL(baseURL).origin;
        const denied = await viewer.page.request.get(
          `${origin}${spoolman}/printers/${printerId}/ownership`,
        );
        expect(denied.status()).toBe(403);
        expect((await viewer.page.request.get(`${origin}${receipts}`)).status()).toBe(403);
        expect(
          (
            await viewer.page.request.post(`${origin}${receipts}/1/reconcile`, {
              data: { resolution: "already_accounted" },
            })
          ).status(),
        ).toBe(403);
        expect((await request.get(`${origin}${receipts}`)).status()).toBe(401);
      } finally {
        await viewer.context.close();
      }
    } finally {
      if (printerId !== undefined) await page.request.delete(`/api/v1/printers/${printerId}`);
      if (memberId !== undefined) await page.request.delete(`/api/v1/admin/users/${memberId}`);
    }
  });
});
