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

      await page.goto(`/?q=${name}`);
      await collapseNavigationSidebar(page);
      await expect(modelCard(page, name)).toHaveCount(1);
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

  test("keeps one still dialog while its code downloads", async ({ page }) => {
    const name = `slow-dialog-${Date.now()}`;
    await withInspectorModel(page, page.request, name, async (model) => {
      const other = await addRevision(
        page,
        model.modelId,
        {
          name: `${name}-B.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(`${name}-B`)),
        },
        { revision_label: "Candidate" },
      );
      const code = Promise.withResolvers<void>();
      await page.route(/\/send-to-buttons[^/]*$/, async (route) => {
        await code.promise;
        await route.continue();
      });
      await page.goto(`/models/${model.modelId}?tab=revisions&revision=${other.id}`);
      await collapseNavigationSidebar(page);
      const prepare = page.getByRole("button", { name: "Prepare print", exact: true });
      await prepare.click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await expect(dialog).toHaveCSS("opacity", "1");
      await expect(dialog.locator('[aria-busy="true"]')).toBeVisible();
      const reserved = await dialog.boundingBox();
      await page.screenshot({ path: test.info().outputPath("waiting.png") });

      const frames = await page.evaluateHandle(() => {
        const seen: { opacity: number[]; box: number[] }[] = [];
        let frame: number;
        const sample = () => {
          const panel = document.querySelector("[role=dialog]");
          const layers = [panel?.previousElementSibling, panel].filter((layer) => layer != null);
          const { x, y, width, height } = panel?.getBoundingClientRect() ?? new DOMRect();
          seen.push({
            opacity: layers.map((layer) => Number(getComputedStyle(layer).opacity)),
            box: [x, y, width, height],
          });
          frame = requestAnimationFrame(sample);
        };
        sample();
        return () => {
          cancelAnimationFrame(frame);
          return seen;
        };
      });
      code.resolve();
      await expect(dialog.getByRole("button", { name: "Revision", exact: true })).toContainText(
        "Rev 2",
      );
      await expect(dialog).toHaveCSS("opacity", "1");
      const seen = await frames.evaluate((stop) => stop());
      await frames.dispose();
      await page.screenshot({ path: test.info().outputPath("ready.png") });
      await test.info().attach("frames", { body: JSON.stringify(seen) });

      expect(new Set(seen.map(({ opacity }) => opacity.join()))).toEqual(new Set(["1,1"]));
      expect(new Set(seen.map(({ box }) => box.join()))).toEqual(
        new Set([[reserved?.x, reserved?.y, reserved?.width, reserved?.height].join()]),
      );
      expect(await dialog.evaluate((panel) => panel.contains(document.activeElement))).toBe(true);
      await page.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
      await expect(prepare).toBeFocused();
    });
  });
});
