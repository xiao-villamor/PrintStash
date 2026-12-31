/** One recommended Revision feeds the card, the inspector and the print dialog. */
import { expect, test } from "./helpers";
import {
  addRevision,
  openInspector,
  openSendDialog,
  withInspectorModel,
} from "./library-inspector";
import { collapseNavigationSidebar, gcodeFor, modelCard } from "./util";

test.describe("library revision", () => {
  test("uses the recommended revision everywhere while a newer one exists", async ({ page }) => {
    const name = `one-revision-${Date.now()}`;
    await withInspectorModel(page, page.request, name, async (model) => {
      const newest = await addRevision(
        page,
        model.modelId,
        {
          name: `${name}-B.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(`${name}-B`)),
        },
        { revision_label: "Candidate" },
      );
      expect(newest.id).not.toBe(model.fileId);

      await page.goto("/");
      await collapseNavigationSidebar(page);
      await modelCard(page, name).hover();
      await expect(page.getByRole("button", { name: "Print Rev 2" })).toHaveCount(0);
      const downloaded = page.waitForRequest(/\/api\/v1\/files\/\d+\/download/);
      await page.getByRole("button", { name: "Download Rev 1", exact: true }).first().click();
      expect(new URL((await downloaded).url()).pathname).toBe(
        `/api/v1/files/${model.fileId}/download`,
      );

      const fromCard = page.waitForRequest(/\/fleet\/failed-destination\?/);
      await page.getByRole("button", { name: "Print Rev 1", exact: true }).first().click();
      expect(new URL((await fromCard).url()).searchParams.get("file_id")).toBe(
        String(model.fileId),
      );
      const dialog = page.getByRole("dialog", { name: /^Send (Rev \d+ )?to printer$/ });
      await expect(dialog).toBeVisible();
      await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
      await expect(dialog).toHaveCount(0);

      await openInspector(page, model);
      await page.screenshot({
        animations: "disabled",
        path: test.info().outputPath("inspector.png"),
      });
      const fromInspector = page.waitForRequest(/\/fleet\/failed-destination\?/);
      const send = await openSendDialog(page);
      expect(new URL((await fromInspector).url()).searchParams.get("file_id")).toBe(
        String(model.fileId),
      );
      await expect(send.getByRole("button", { name: "Revision", exact: true })).toContainText(
        "Rev 1 · Recommended",
      );
      await page.screenshot({ animations: "disabled", path: test.info().outputPath("dialog.png") });
    });
  });
});
