/** A file that failed on one printer goes to another only when somebody says so. */
import type { Page } from "@playwright/test";
import type { PrinterRead } from "@/types";
import { expect, test } from "./helpers";
import {
  addRevision,
  observeSends,
  openInspector,
  openSendDialog,
  withInspectorModel,
  type InspectorModel,
} from "./library-inspector";
import { collapseNavigationSidebar, gcodeFor, ingestModelFixture, modelCard } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

async function withFailedPrint(
  page: Page,
  name: string,
  use: (model: InspectorModel, other: PrinterRead) => Promise<void>,
) {
  await withInspectorModel(page, page.request, name, async (model) => {
    const added = await page.request.post("/api/v1/printers", {
      data: { name: `${name} Plus`, provider: "moonraker", moonraker_url: emulator },
    });
    expect(added.status(), await added.text()).toBe(201);
    const other: PrinterRead = await added.json();
    try {
      const failure = await page.request.post(`/api/v1/models/${model.modelId}/print-jobs`, {
        data: { file_id: model.fileId, printer_id: model.printer.id, state: "failed" },
      });
      expect(failure.ok(), await failure.text()).toBe(true);
      await use(model, other);
    } finally {
      expect((await page.request.delete(`/api/v1/printers/${other.id}`)).ok()).toBe(true);
    }
  });
}

test.describe("failed destination", () => {
  test("asks before the library card sends a failed file to another printer", async ({ page }) => {
    await withFailedPrint(page, `failed-card-${Date.now()}`, async (model, other) => {
      const sends = observeSends(page);
      await page.goto("/");
      await collapseNavigationSidebar(page);
      await modelCard(page, model.name).hover();
      await page.getByRole("button", { name: "Print Rev 1", exact: true }).first().click();
      const dialog = page.getByRole("dialog", { name: /^Send (Rev \d+ )?to printer$/ });
      await expect(
        dialog.getByText(`The last print of this file failed on ${model.printer.name}.`),
      ).toBeVisible();
      const destination = dialog.getByRole("button", { name: "Destination" });
      await expect(destination).toContainText(model.printer.name);
      await expect(destination).not.toContainText(other.name);

      await destination.click();
      await page
        .getByRole("option", { name: new RegExp(`^${model.printer.name}(?! Plus)`) })
        .click();
      await page.getByRole("option", { name: new RegExp(`^${other.name}`) }).click();
      await page.getByRole("button", { name: "Done" }).click();
      await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
      const review = page.getByRole("dialog", { name: "Use another printer?" });
      await expect(review).toContainText(other.name);
      await review.getByRole("button", { name: "Use this printer" }).click({ trial: true });
      await page.screenshot({ path: test.info().outputPath("card-review.png") });
      expect(sends).toHaveLength(0);
      await review.getByRole("button", { name: "Use this printer" }).click();
      await expect.poll(() => sends).toEqual([`/api/v1/printers/${other.id}/send`]);
    });
  });

  test("asks before the inspector sends a failed file to another printer", async ({ page }) => {
    await withFailedPrint(page, `failed-panel-${Date.now()}`, async (model, other) => {
      const newer = Buffer.from(gcodeFor(`${model.name}-B`));
      await addRevision(
        page,
        model.modelId,
        { name: `${model.name}-B.gcode`, mimeType: "text/plain", buffer: newer },
        { revision_label: "Candidate" },
      );
      const sends = observeSends(page);
      await openInspector(page, { ...model, printer: other });
      const dialog = await openSendDialog(page);
      await expect(
        dialog.getByText(`The last print of this file failed on ${model.printer.name}.`),
      ).toBeVisible();
      await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(other.name);
      await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
      const review = page.getByRole("dialog", { name: "Use another printer?" });
      await expect(review).toContainText(other.name);
      await review.getByRole("button", { name: "Use this printer" }).click({ trial: true });
      await page.screenshot({ path: test.info().outputPath("inspector-review.png") });
      expect(sends).toHaveLength(0);
      await review.getByRole("button", { name: "Use this printer" }).click();
      await expect.poll(() => sends).toEqual([`/api/v1/printers/${other.id}/send`]);
    });
  });

  test("asks before a failed file goes to another printer", async ({ page }) => {
    const stamp = Date.now();
    const add = async (name: string): Promise<PrinterRead> => {
      const added = await page.request.post("/api/v1/printers", {
        data: { name, provider: "moonraker", moonraker_url: emulator },
      });
      expect(added.status(), await added.text()).toBe(201);
      return added.json();
    };
    const first = await add(`Neptune 4 ${stamp}`);
    const other = await add(`Neptune 4 Plus ${stamp}`);
    const name = `e2e-failed-${stamp}`;
    await ingestModelFixture(page, name, "gcode");
    await page.goto("/");
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href!.match(/\/models\/(\d+)/)![1]);
    const model = await (await page.request.get(`/api/v1/models/${modelId}`)).json();

    const failure = await page.request.post(`/api/v1/models/${modelId}/print-jobs`, {
      data: { file_id: model.files[0].id, printer_id: first.id, state: "failed" },
    });
    expect(failure.ok(), await failure.text()).toBe(true);
    const jobs = async (): Promise<{ printer_id: number }[]> =>
      (await page.request.get(`/api/v1/models/${modelId}/print-jobs`)).json();
    expect(await jobs()).toHaveLength(1);

    await page.goto(`/models/${modelId}`);
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await expect(
      dialog.getByText(`The last print of this file failed on ${first.name}.`),
    ).toBeVisible();
    const destination = dialog.getByRole("button", { name: "Destination" });
    await expect(destination).toContainText(first.name);
    await expect(destination).not.toContainText(other.name);

    await destination.click();
    await page.getByRole("option", { name: new RegExp(`^${first.name}`) }).click();
    await page.getByRole("option", { name: new RegExp(`^${other.name}`) }).click();
    await page.getByRole("button", { name: "Done" }).click();
    await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
    const review = page.getByRole("dialog", { name: "Use another printer?" });
    await expect(review).toContainText(other.name);
    expect(await jobs()).toHaveLength(1);
    await review.getByRole("button", { name: "Use this printer" }).click();
    await expect.poll(async () => (await jobs()).length, { timeout: 30_000 }).toBe(2);
    expect((await jobs()).map((job) => job.printer_id).sort()).toEqual([first.id, other.id].sort());
  });
});
