/**
 * The G-code layer slider owns the preview's side controls. Mesh camera
 * overlays must never intercept a layer click on phones or desktop.
 * The real PrusaSlicer fixture exercises parsing and actual input events.
 */
import { readFile } from "node:fs/promises";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";
import { test, expect } from "./helpers";
import { gcodeFor, openModelPage, uploadModel } from "./util";

test.describe("Mobile G-code preview", () => {
  test.use(PIXEL_9);

  test("keeps the selected layer when turning a phone", async ({ page }) => {
    const name = `e2e-phone-layers-${Date.now()}`;
    await uploadModel(page, name, {
      mesh: true,
      gcodeFile: {
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(`${gcodeFor(name)}\nG1 X10 Y10 E1\nG1 Z0.4\nG1 X20 Y10 E2`),
      },
    });
    await openModelPage(page, name);
    const modelId = new URL(page.url()).pathname.split("/").at(-1);
    try {
      const preview = page.getByRole("region", { name: "Preview", exact: true });
      await preview.getByRole("button", { name: "G-code", exact: true }).tap();
      const layer = preview.getByRole("spinbutton", { name: "Layer number" });
      await expect(layer).toHaveValue("2");
      await expect(preview.getByRole("tab", { name: "View", exact: true })).toBeVisible();
      await preview.getByRole("button", { name: "Previous layer" }).tap();
      await expect(layer).toHaveValue("1");
      await page.setViewportSize(PIXEL_9_LANDSCAPE);
      await layer.scrollIntoViewIfNeeded();
      await expect(layer).toBeInViewport({ ratio: 1 });
      await expect(layer).toHaveValue("1");
      await preview.getByRole("button", { name: "Next layer" }).tap();
      await expect(layer).toHaveValue("2");
      await page.setViewportSize(PIXEL_9.viewport);
      await expect(layer).toHaveValue("2");
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBeTruthy();
      expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBeTruthy();
    }
  });
});

test.describe("G-code layer controls", () => {
  for (const width of [320, 390, 1440]) {
    test(`scrubs the full G-code slider at ${width}px`, async ({ page }, testInfo) => {
      const name = `layer-controls-${width}-${Date.now()}`;
      const fixture = await readFile(
        new URL("../../../backend/tests/fixtures/bgcode/prusaslicer.gcode", import.meta.url),
      );
      await uploadModel(page, name, {
        mesh: true,
        gcodeFile: {
          name: `${name}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.concat([fixture, Buffer.from(`\n; ${name}\n`)]),
        },
      });
      await page.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
      await openModelPage(page, name);
      const modelId = new URL(page.url()).pathname.split("/").at(-1);
      try {
        await expect(page.getByRole("button", { name: "Fit to view" })).toBeEnabled({
          timeout: 30_000,
        });
        await page.getByRole("button", { name: "G-code", exact: true }).click();
        const slider = page.getByRole("slider", { name: "Current layer" });
        await expect(slider).toBeVisible({ timeout: 30_000 });
        await expect(slider).toHaveAttribute("max", "30");
        await expect(page.getByRole("button", { name: "Fit to view" })).toBeEnabled();
        await slider.scrollIntoViewIfNeeded();
        await slider.focus();
        await slider.press("Home");
        await expect(slider).toHaveValue("0");

        for (const fraction of [0.1, 0.8, 0.95]) {
          const bounds = await slider.boundingBox();
          expect(bounds).not.toBeNull();
          const point = {
            x: bounds!.x + bounds!.height / 2 + (bounds!.width - bounds!.height) * fraction,
            // Native range thumbs stop half their width before either endpoint.
            y: bounds!.y + bounds!.height / 2,
          };
          expect(
            await slider.evaluate(
              (element, target) => document.elementFromPoint(target.x, target.y) === element,
              point,
            ),
          ).toBe(true);
          await page.mouse.click(point.x, point.y);
          await expect
            .poll(async () => Number(await slider.inputValue()))
            .toBeGreaterThanOrEqual(Math.round(30 * fraction) - 2);
          await expect
            .poll(async () => Number(await slider.inputValue()))
            .toBeLessThanOrEqual(Math.round(30 * fraction) + 2);
        }
        await page.screenshot({ path: testInfo.outputPath(`layers-${width}.png`) });
        await page.getByRole("button", { name: "3D model", exact: true }).click();
        await expect(page.getByRole("button", { name: "Fit to view" })).toBeEnabled({
          timeout: 30_000,
        });
      } finally {
        expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBeTruthy();
        expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBeTruthy();
      }
    });
  }
});
