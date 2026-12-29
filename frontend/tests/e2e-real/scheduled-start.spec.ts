/** A queued print waits for its hour on the server, and follows the tariff until it starts. */
import { expect, test, type Page } from "./helpers";
import { collapseNavigationSidebar, ingestModelFixture, openModelPage } from "./util";
import type { PrinterRead, PrintJobRead } from "@/types";

const emulatorOrigin = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;
const HOUR = 3_600_000;

function localMinute(at: Date): string {
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function starts(at: Date): string {
  const day = new Intl.DateTimeFormat("en", { weekday: "short" }).format(at);
  return `Starts ${day} ${localMinute(at).slice(11)}`;
}

function oneCheapUtcHour(cheapHour: number, previousVersion: number | null) {
  const rate = (start_minute: number, end_minute: number, rate_per_kwh: string) => ({
    start_minute,
    end_minute,
    rate_per_kwh,
  });
  const day = [
    rate(0, cheapHour * 60, "0.30"),
    rate(cheapHour * 60, (cheapHour + 1) * 60, "0.10"),
    rate((cheapHour + 1) * 60, 1440, "0.30"),
  ].filter((band) => band.start_minute < band.end_minute);
  return {
    kind: "calendar",
    previous_version: previousVersion,
    currency: "EUR",
    zone: "UTC",
    weekdays: Array.from({ length: 7 }, () => day),
    exceptions: [],
  };
}

function hourAhead(hours: number): Date {
  return new Date((Math.floor(Date.now() / HOUR) + hours) * HOUR);
}

async function addPrinter(page: Page, name: string): Promise<PrinterRead> {
  const added = await page.request.post("/api/v1/printers", {
    data: { name, provider: "moonraker", moonraker_url: emulatorOrigin },
  });
  expect(added.status()).toBe(201);
  const printer: PrinterRead = await added.json();
  await expect
    .poll(async () => {
      const rows: PrinterRead[] = await (await page.request.get("/api/v1/printers")).json();
      return rows.find(({ id }) => id === printer.id)?.status;
    })
    .toBe("ready");
  return printer;
}

async function openQueueComposer(page: Page, model: string, printer: string) {
  await page.goto("/");
  await collapseNavigationSidebar(page);
  await openModelPage(page, model);
  await page.getByRole("tab", { name: /^Print/ }).click();
  await page.getByRole("button", { name: "Prepare print", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
  await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
  await dialog.getByRole("button", { name: "Printer", exact: true }).click();
  await page.getByRole("option", { name: new RegExp(`^${printer}\\b`) }).click();
  return dialog;
}

async function queuedJob(page: Page, printer: PrinterRead): Promise<PrintJobRead> {
  const jobs: PrintJobRead[] = await (await page.request.get("/api/v1/fleet/queue")).json();
  const job = jobs.find(({ printer_id }) => printer_id === printer.id);
  if (!job) throw new Error(`No job for ${printer.name}`);
  return job;
}

test.describe("scheduled start", () => {
  test("a print waits for its time until Start now sends it", async ({ page }) => {
    const model = `e2e-start-${Date.now()}`;
    const printer = await addPrinter(page, `${model}-printer`);
    await ingestModelFixture(page, model, "gcode");
    const at = hourAhead(30);

    const dialog = await openQueueComposer(page, model, printer.name);
    await dialog.getByRole("radio", { name: "At a time", exact: true }).check();
    await expect(dialog.getByText(/^Nobody may be there when it starts/)).toBeVisible();
    await dialog.getByLabel("Start at", { exact: true }).fill(localMinute(at));
    await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();
    await expect(dialog).toHaveCount(0);

    await page.goto("/printers?tab=queue");
    const row = page.locator(".queue-register-row").filter({ hasText: model });
    await expect(row).toContainText(starts(at));
    expect((await queuedJob(page, printer)).state).toBe("queued");
    await page.reload();
    await expect(row).toContainText(starts(at));

    await row.getByRole("button", { name: /^Start .* now$/ }).click();
    await expect
      .poll(async () => (await queuedJob(page, printer)).state, { timeout: 30_000 })
      .not.toBe("queued");
    expect((await queuedJob(page, printer)).scheduled_start_at).toBeNull();
    await page.request.delete(`/api/v1/printers/${printer.id}`);
  });

  test("a cheapest start moves with the printer's tariff", async ({ page }) => {
    const model = `e2e-cheap-${Date.now()}`;
    const printer = await addPrinter(page, `${model}-printer`);
    const tariffs = `/api/v1/printers/${printer.id}/energy-tariffs`;
    await ingestModelFixture(page, model, "gcode");
    const first = hourAhead(5);
    const published = await page.request.post(tariffs, {
      data: oneCheapUtcHour(first.getUTCHours(), null),
    });
    expect(published.status(), await published.text()).toBe(201);

    const dialog = await openQueueComposer(page, model, printer.name);
    await dialog.getByRole("radio", { name: "When electricity is cheapest" }).check();
    await expect(
      dialog.getByText(`${starts(first)}, 67% cheaper than starting now`, { exact: true }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();
    await expect(dialog).toHaveCount(0);

    await page.goto("/printers?tab=queue");
    const row = page.locator(".queue-register-row").filter({ hasText: model });
    await expect(row).toContainText(starts(first));

    const moved = hourAhead(9);
    const { version } = await published.json();
    const revised = await page.request.post(tariffs, {
      data: oneCheapUtcHour(moved.getUTCHours(), version),
    });
    expect(revised.status(), await revised.text()).toBe(201);
    await page.reload();
    await expect(row).toContainText(starts(moved));

    await page.request.delete(`/api/v1/fleet/queue/${(await queuedJob(page, printer)).id}`);
    await page.request.delete(`/api/v1/printers/${printer.id}`);
  });
});
