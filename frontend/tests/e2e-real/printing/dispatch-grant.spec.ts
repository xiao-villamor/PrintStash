/**
 * A superuser lets PrintStash send to a printer it only watched, and a queued file starts on it.
 *
 * The printer is an emulator that speaks RaiseTouch over loopback. It counts the starts it
 * receives, so the journey proves that nothing leaves before the switch is on, and that
 * switching it off takes the printer out of the queue again.
 */
import type { PrinterRead } from "@/types";
import { expect } from "../installations/fixtures";
import { test, type Endpoint } from "./native-emulators";
import { enqueue, importPlate, read } from "./workshop";

async function starts({ origin }: Endpoint): Promise<number> {
  return (await (await fetch(`${origin}/health`)).json()).starts;
}

test.describe("Permission to send", () => {
  test("turns a watched Raise3D printer into a queue destination", async ({ monitor }, info) => {
    const { installation, page, startDevice } = monitor;
    const device = await startDevice("idle_raise3d");
    const registered = await page.request.post("/api/v1/printers", {
      data: {
        name: "Workshop Pro2",
        provider: "raise3d",
        raise3d_url: device.url,
        raise3d_password: "test-password",
      },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const printer: PrinterRead = await registered.json();
    const plate = await importPlate(page, "Bracket");
    const settings = `/printers/${printer.id}?tab=settings`;
    const permission = page.getByRole("switch", { name: "Allow PrintStash to send and control" });
    const canStart = async () =>
      (await read<PrinterRead>(page, `printers/${printer.id}`)).capabilities.can_start;

    await test.step("Confirm the address before anything can be sent", async () => {
      await page.goto(settings);
      await expect(permission).not.toBeChecked();
      await expect(page.getByRole("button", { name: "Scheduling & release" })).toHaveCount(0);
      await permission.click();
      const dialog = page.getByRole("dialog", {
        name: "Allow PrintStash to print on Workshop Pro2?",
      });
      await expect(dialog).toContainText(device.url);
      await page.screenshot({ path: info.outputPath("confirm.png"), animations: "disabled" });
      expect(await canStart()).toBe(false);
      await dialog.getByRole("button", { name: "Allow" }).click();
      await expect(permission).toBeChecked();
      await expect(page.getByRole("button", { name: "Scheduling & release" })).toBeVisible();
      await page.screenshot({ path: info.outputPath("allowed.png"), animations: "disabled" });
    });

    await test.step("Start a queued file on the printer", async () => {
      expect(await starts(device)).toBe(0);
      await enqueue({ page, printer, installation }, plate);
      await expect.poll(() => starts(device), { timeout: 60_000 }).toBe(1);
      await page.goto(`/printers/${printer.id}`);
      const job = page.getByRole("region", { name: "Current job" });
      await job.getByRole("button", { name: "Pause", exact: true }).click();
      await expect(job.getByRole("button", { name: "Resume", exact: true })).toBeVisible();
    });

    await test.step("Take the printer out of the queue", async () => {
      await page.goto(settings);
      await permission.click();
      await expect(permission).not.toBeChecked();
      await expect(permission).toBeEnabled();
      expect(await canStart()).toBe(false);
      await expect(page.getByRole("button", { name: "Scheduling & release" })).toHaveCount(0);
    });
  });
});
