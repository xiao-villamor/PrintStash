/** Each tab tells what it last heard from the printer; a silent one never shows it as current. */
import type { Page, WebSocketRoute } from "@playwright/test";
import type { PrinterRead } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, gcodeFor, ingestModelFixture, modelCard } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

async function silenceable(page: Page) {
  const sockets: WebSocketRoute[] = [];
  const link = { silent: false, sockets };
  await page.routeWebSocket(/\/api\/v1\/printers\/\d+\/ws/, (socket) => {
    sockets.push(socket);
    const server = socket.connectToServer();
    server.onMessage((message) => {
      if (!link.silent) socket.send(message);
    });
  });
  return link;
}

test.describe("printer reception", () => {
  test("a silent tab dates what it knows while another tab follows the print", async ({
    page,
    context,
  }) => {
    const added = await page.request.post("/api/v1/printers", {
      data: { name: `Reception ${Date.now()}`, provider: "moonraker", moonraker_url: emulator },
    });
    expect(added.status()).toBe(201);
    const printer: PrinterRead = await added.json();
    const name = `e2e-reception-${Date.now()}`;
    expect(gcodeFor(name)).toContain("G1");
    await ingestModelFixture(page, name, "gcode");
    await page.goto("/");
    const href = await modelCard(page, name).getAttribute("href");
    const model = await (
      await page.request.get(`/api/v1/models/${href!.match(/\/models\/(\d+)/)![1]}`)
    ).json();
    const fileId = model.files.find((file: { file_type: string }) => file.file_type === "gcode").id;

    const other = await context.newPage();
    await other.clock.install();
    const link = await silenceable(other);
    for (const tab of [page, other]) {
      await tab.goto(`/printers/${printer.id}`);
      await collapseNavigationSidebar(tab);
      await expect(tab.getByText("Live", { exact: true })).toBeVisible({ timeout: 30_000 });
    }
    const current = (tab: Page) => tab.getByRole("region", { name: "Current job" });
    await expect(current(page).getByText("Ready", { exact: true })).toBeVisible();
    await expect(current(other).getByText("Ready", { exact: true })).toBeVisible();

    link.silent = true;
    await other.clock.fastForward("05:00");
    await expect(other.getByText("Live", { exact: true })).toHaveCount(0);
    await expect(current(other).getByText("Ready", { exact: true })).toHaveCount(0);
    await expect(other.getByText(/Last reading/).first()).toBeVisible();

    const sent = await page.request.post(`/api/v1/printers/${printer.id}/send`, {
      data: { file_id: fileId, start_print: true },
    });
    expect(sent.ok(), await sent.text()).toBe(true);
    await expect(current(page).getByText(name, { exact: false }).first()).toBeVisible({
      timeout: 30_000,
    });
    await expect(page.getByText("Live", { exact: true })).toBeVisible();
    await expect(other.getByText("Live", { exact: true })).toHaveCount(0);
    await expect(current(other)).not.toContainText(name);

    link.silent = false;
    await link.sockets.at(-1)!.close();
    await other.clock.runFor(30_000);
    await expect(other.getByText("Live", { exact: true })).toBeVisible({ timeout: 30_000 });
    await expect(current(other)).toContainText(name);
    await other.close();
  });
});
