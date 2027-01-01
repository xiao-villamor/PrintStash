/** A sent file is not a print, and a person's answer decides beside what the printer reported. */
import type { Page } from "@playwright/test";
import type { PrinterRead, PrintJobRead } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, ingestModelFixture, modelCard } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

async function addPrinter(page: Page): Promise<PrinterRead> {
  const added = await page.request.post("/api/v1/printers", {
    data: { name: `Outcomes ${Date.now()}`, provider: "moonraker", moonraker_url: emulator },
  });
  expect(added.status()).toBe(201);
  const printer: PrinterRead = await added.json();
  await expect
    .poll(
      async () => (await (await page.request.get(`/api/v1/printers/${printer.id}`)).json()).status,
      { timeout: 30_000 },
    )
    .toBe("ready");
  return printer;
}

async function gcodeFileId(page: Page, name: string): Promise<number> {
  await ingestModelFixture(page, name, "gcode");
  await page.goto("/");
  const href = await modelCard(page, name).getAttribute("href");
  const model = await (
    await page.request.get(`/api/v1/models/${href!.match(/\/models\/(\d+)/)![1]}`)
  ).json();
  return model.files.find((file: { file_type: string }) => file.file_type === "gcode").id;
}

test.describe("print outcomes", () => {
  test.afterEach(async ({ page }) => {
    const printers: PrinterRead[] = await (await page.request.get("/api/v1/printers")).json();
    for (const { id, name } of printers)
      if (name.startsWith("Outcomes "))
        expect((await page.request.delete(`/api/v1/printers/${id}`)).ok()).toBe(true);
  });

  test("tells a sent file from a judged cancellation in Print history", async ({ page }) => {
    const printer = await addPrinter(page);
    const api = `/api/v1/printers/${printer.id}`;
    const fileId = await gcodeFileId(page, `e2e-outcomes-${Date.now()}`);
    const send = async (start: boolean): Promise<PrintJobRead> => {
      const sent = await page.request.post(`${api}/send`, {
        data: { file_id: fileId, start_print: start },
      });
      expect(sent.ok(), await sent.text()).toBe(true);
      return sent.json();
    };
    const jobState = async (id: number) =>
      (await (await page.request.get(`${api}/jobs?job_id=${id}`)).json())[0].state;

    const transfer = await send(false);
    await expect.poll(() => jobState(transfer.id), { timeout: 30_000 }).toBe("completed");
    const print = await send(true);
    await expect.poll(() => jobState(print.id), { timeout: 30_000 }).toBe("printing");
    expect((await page.request.post(`${api}/cancel`)).ok()).toBe(true);
    await expect.poll(() => jobState(print.id), { timeout: 30_000 }).toBe("cancelled");

    await page.goto(`/printers/${printer.id}?tab=jobs`);
    await collapseNavigationSidebar(page);
    const history = page.getByRole("table", { name: "Print history" });
    const row = (id: number) => history.getByRole("row").filter({ hasText: `Run #${id}` });
    const outcome = page.getByRole("combobox", { name: "Outcome" });
    await expect(row(transfer.id)).toContainText("Sent to printer");
    await expect(row(transfer.id)).not.toContainText("Completed");
    await expect(row(print.id)).toContainText("Cancelled");
    const runs = await history.getByRole("row", { name: /Run #/ }).count();
    const sentRows = await history.getByRole("row", { name: /Sent to printer/ }).count();
    await expect(
      page.getByText(new RegExp(`^${runs - sentRows} runs? · ${sentRows} files? sent$`)),
    ).toBeVisible();

    await row(print.id).getByRole("button").click();
    const run = page.getByRole("complementary", { name: "Selected run" });
    await run.getByRole("button", { name: "Record partial result", exact: true }).click();
    const answer = page.getByRole("dialog");
    await answer.getByRole("radio", { name: "Yes", exact: true }).check();
    await answer.getByRole("button", { name: "Save", exact: true }).click();
    await expect(row(print.id)).toContainText("Printer reported: Cancelled");
    await outcome.selectOption("completed");
    await expect(row(print.id)).toContainText("Came out well");
    await expect(row(transfer.id)).toHaveCount(0);

    await run.getByRole("button", { name: /Came out well/ }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Remove answer" }).click();
    await expect(row(print.id)).toHaveCount(0);
    await outcome.selectOption("cancelled");
    await expect(row(print.id)).not.toContainText("Printer reported");
  });
});
