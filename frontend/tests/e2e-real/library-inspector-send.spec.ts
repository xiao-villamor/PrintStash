/** A live Library refresh must not redirect an inspector upload to the recommended Revision. */
import type { Locator } from "@playwright/test";
import { expect, test as realTest } from "./helpers";
import {
  addRevision,
  chooseRevision,
  expectSingleDelivery,
  observeSends,
  openInspector,
  openSendDialog,
  printerFiles,
  refreshInspector,
  revisionPicker,
  withInspectorModel,
  type InspectorModel,
} from "./library-inspector";
import { gcodeFor } from "./util";

type Inspector = InspectorModel & { bytes: Buffer; dialog: Locator; sends: string[] };

const test = realTest.extend<{ inspector: Inspector }>({
  inspector: async ({ page, request }, use) => {
    const name = `inspector-${Date.now()}`;
    await withInspectorModel(page, request, name, async (model) => {
      const bytes = Buffer.from(gcodeFor(`${name}-B`));
      const second = await addRevision(
        page,
        model.modelId,
        { name: `${name}-B.gcode`, mimeType: "text/plain", buffer: bytes },
        { revision_label: "Candidate" },
      );
      const sends = observeSends(page);
      await openInspector(page, model);
      const dialog = await openSendDialog(page);
      const revision = revisionPicker(dialog);
      await expect(revision).toContainText("Rev 1 · Recommended");
      await chooseRevision(page, dialog, /^Rev 2 · Candidate/);
      await expect(revision).toContainText("Rev 2 · Candidate");
      await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(
        model.printer.name,
      );
      expect(sends).toHaveLength(0);
      await use({ ...model, fileId: second.id, bytes, dialog, sends });
    });
  },
});

test.describe("Library inspector delivery", () => {
  test(
    "@critical uploads the chosen revision once after a live inspector refresh",
    { tag: "@pr-smoke" },
    async ({ page, request, inspector }) => {
      const { modelId, printer, fileId, dialog, sends } = inspector;
      await refreshInspector(page, modelId, { fileId, label: "Reviewed" }, async () => {
        await page.context().setOffline(true);
        await page.context().setOffline(false);
      });
      await expect(revisionPicker(dialog)).toContainText("Rev 2 · Reviewed");
      await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(printer.name);
      await expect(
        dialog.getByRole("checkbox", { name: "Start print immediately" }),
      ).not.toBeChecked();
      expect(sends).toHaveLength(0);

      const target = `/api/v1/printers/${printer.id}/send`;
      const sent = page.waitForResponse(
        (response) =>
          response.request().method() === "POST" && new URL(response.url()).pathname === target,
      );
      await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
      await expectSingleDelivery(page, request, await sent, { ...inspector, plate: null });
    },
  );

  test("cancels the chosen revision without sending", async ({ page, request, inspector }) => {
    const { dialog, sends, name, modelId } = inspector;
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(
      page.locator("#model-drawer").getByRole("button", { name: "Send to printer" }),
    ).toBeVisible();
    const jobs = await page.request.get(`/api/v1/models/${modelId}/print-jobs`);
    expect(await jobs.json()).toEqual([]);
    expect(await printerFiles(request, name)).toEqual([]);
    expect(sends).toHaveLength(0);
  });
});
