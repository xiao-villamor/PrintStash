/** Touch navigation, previews and Library inspectors retain their actions through rotation. */
import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { aBuild, aMetadata, aModel, aRevision } from "../../src/test-support/factories";
import type { DocumentRead } from "../../src/types";
import { useMockApi } from "./_setup";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";

useMockApi();

test.use({ viewport: { width: 320, height: 568 } });

test.describe("Pixel 9", () => {
  test.use(PIXEL_9);

  test("keeps the Library return above the unique model title", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/models/1?return=%2F%3Ftype%3Dall");
    const toolbar = page.getByRole("banner");
    const title = page.getByRole("heading", { level: 1, name: "skadis_kitchen-roll_screw" });
    await expect(title).toBeInViewport({ ratio: 1 });
    await expect(toolbar.getByText("skadis_kitchen-roll_screw")).not.toBeVisible();
    const back = toolbar.getByRole("link", { name: "Volver a la biblioteca", exact: true });
    await expect(back).toHaveText("Biblioteca");
    await page.getByRole("button", { name: "Alejar", exact: true }).scrollIntoViewIfNeeded();
    await expect(back).toBeInViewport({ ratio: 1 });
    await toolbar.getByRole("button", { name: "Notificaciones" }).tap();
    await expect(page.getByRole("dialog", { name: "Notificaciones" })).toBeInViewport();
    await page.keyboard.press("Escape");
    await back.tap();
    await expect(page).toHaveURL(/\/\?type=all/);
    const tree = page.getByRole("banner").getByRole("button", { name: "Colecciones", exact: true });
    await tree.tap();
    await expect(page.getByRole("dialog", { name: "Biblioteca" })).toBeInViewport();
  });

  test("keeps a single model heading across landscape tree sizes", async ({ page }) => {
    await page.goto("/models/1?tab=revisions");
    const name = "skadis_kitchen-roll_screw";
    const title = page.getByRole("heading", { level: 1, name });
    await expect(title).toBeVisible();
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    const toolbar = page.getByRole("banner");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    const tree = toolbar.getByRole("button", { name: "Toggle sidebar" });
    for (const expanded of ["true", "false"]) {
      if ((await tree.getAttribute("aria-expanded")) !== expanded) await tree.tap();
      await expect(tree).toHaveAttribute("aria-expanded", expanded);
      await expect(toolbar.getByRole("link", { name: "Back to Library" })).toBeVisible();
      await expect(toolbar.getByText(name)).toBeHidden();
      await expect(title).toBeVisible();
      await expect(
        page.getByRole("button", { name: "More model actions", exact: true }),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: `Rename ${name}` })).toBeHidden();
      await expect(page.getByRole("button", { name: "Original filename STL" })).toBeVisible();
      await expect(preview.getByText(`${name}.stl`, { exact: true })).toBeHidden();
    }
  });

  test("reaches the revision controls on a short landscape phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.setViewportSize({ width: 923, height: 341 });
    await page.goto("/models/1?tab=revisions");
    const tree = page.getByRole("banner").getByRole("button", { name: "Alternar barra lateral" });
    await expect(tree).toBeVisible();
    if ((await tree.getAttribute("aria-expanded")) === "true") await tree.tap();
    const panel = page.getByRole("tabpanel", { name: "Impresión", exact: true });
    const add = panel.getByRole("button", { name: "Añadir revisión", exact: true });
    await add.scrollIntoViewIfNeeded();
    expect(await panel.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    await expect(add).toBeInViewport({ ratio: 1 });
    await add.tap();
    await expect(page.getByRole("dialog", { name: "Añadir revisión G-code" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(add).toBeFocused();
    await expect(add).toBeInViewport({ ratio: 1 });
  });

  async function openPhoneModel(page: Page) {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    const name = "the-over-engineered-backpack-wall-mount-v2";
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          name,
          files: [
            aRevision({
              id: 1,
              file_type: "stl",
              original_filename: `${name}.stl`,
              metadata: aMetadata({ bbox_x_mm: 38.1, bbox_y_mm: 82.6, bbox_z_mm: 42.1 }),
            }),
          ],
        }),
      }),
    );
    await page.goto("/models/1");
    await expect(page.getByRole("heading", { name, level: 1 })).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    return name;
  }

  test("keeps phone preview measurements together", async ({ page }) => {
    await openPhoneModel(page);
    const dimensions = page.getByText("38,1×82,6×42,1 mm", { exact: true });
    await expect(dimensions).toBeVisible();
    for (const viewport of [PIXEL_9.viewport, { width: 320, height: 568 }]) {
      await page.setViewportSize(viewport);
      const lines = await dimensions.evaluate(
        (el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight),
      );
      expect(lines).toBeLessThan(1.1);
      await expect(page.getByText(/Arrastra para orbitar/)).toBeHidden();
      const resolution = page.getByRole("combobox", { name: "Resolución de las capturas" });
      expect((await resolution.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    const overlay = page.getByRole("button", { name: "Dimensiones", exact: true });
    await overlay.tap();
    await expect(dimensions).toBeHidden();
    await overlay.tap();
    await expect(dimensions).toBeVisible();
  });

  test("offers one edit action for the phone model heading", async ({ page }) => {
    const name = await openPhoneModel(page);
    const more = page.getByRole("button", { name: "Más acciones del modelo", exact: true });
    const favorite = page.getByRole("button", { name: `Añadir ${name} a favoritos` });
    for (const viewport of [PIXEL_9.viewport, { width: 320, height: 568 }]) {
      await page.setViewportSize(viewport);
      const title = page.getByRole("heading", { level: 1, name });
      expect(
        await title.evaluate((el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
      ).toBeLessThan(3.1);
      await expect(title).toHaveText(name);
      await expect(page.getByRole("button", { name: /^Renombrar / })).toHaveCount(0);
      for (const control of [favorite, more]) {
        const bounds = (await control.boundingBox())!;
        expect(Math.min(bounds.height, bounds.width)).toBeGreaterThanOrEqual(44);
      }
      await more.tap();
      await expect(page.getByRole("menuitem", { name: "Editar detalles" })).toHaveCount(1);
      await page.keyboard.press("Escape");
      await expect(page.getByRole("menu")).toHaveCount(0);
    }
    await more.tap();
    await page.getByRole("menuitem", { name: "Editar detalles" }).tap();
    const modal = page.getByRole("dialog", { name: "Editar detalles del modelo" });
    const field = modal.getByRole("textbox", { name: "Nombre", exact: true });
    await expect(field).toHaveValue(name);
    await field.fill("Cambio temporal");
    await modal.getByRole("button", { name: "Cancelar", exact: true }).tap();
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
    await expect(more).toBeFocused();
  });

  test("returns from the focused description editor after rotation", async ({ page }) => {
    await page.goto("/models/1");
    const description = page.getByRole("button", { name: "Add description" });
    await description.tap();
    const dialog = page.getByRole("dialog", { name: "Add description" });
    const field = dialog.getByRole("textbox", { name: "Description" });
    await expect(field).toBeFocused();
    await expect(field).toBeInViewport({ ratio: 1 });
    await expect(dialog).toHaveCSS("scale", "none");
    for (const name of ["Close", "Cancel", "Save changes"]) {
      const control = dialog.getByRole("button", { name, exact: true });
      await expect(control).toBeInViewport({ ratio: 1 });
      const box = (await control.boundingBox())!;
      expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
    }
    await field.fill("## Assembly guide");
    await dialog.getByRole("tab", { name: "Preview" }).tap();
    await expect(dialog.getByRole("heading", { name: "Assembly guide" })).toBeVisible();
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await dialog.getByRole("button", { name: "Cancel" }).tap();
    await expect(description).toBeFocused();
    await expect(description).toBeInViewport();
    await expect(page.getByRole("heading", { name: "Assembly guide" })).toHaveCount(0);
  });

  test("reveals the complete source filename from the phone preview format", async ({ page }) => {
    await page.goto("/models/1");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    const filename = preview.getByText("skadis_kitchen-roll_screw.stl", { exact: true });
    const source = preview.getByRole("button", { name: "Original filename STL" });
    await expect(source).toBeVisible();
    await expect(filename).toBeHidden();
    await source.tap();
    await expect(filename).toBeInViewport({ ratio: 1 });
    expect(await filename.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await source.press("Escape");
    await expect(source).toBeFocused();
    await expect(source).toHaveAttribute("aria-expanded", "false");
    await expect(filename).toBeHidden();
    await expect(page).toHaveURL(/\/models\/1$/);
    await page.getByRole("button", { name: "G-code", exact: true }).tap();
    await expect(preview.getByRole("button", { name: "Original filename G-code" })).toBeVisible();
  });

  test("dismisses the filename before leaving the expanded preview", async ({ page }) => {
    await page.goto("/models/1");
    const file = page.getByRole("button", { name: "Original filename STL" });
    const details = page.getByRole("tabpanel", { name: "Overview" });
    await expect(details).toBeVisible();
    await page.keyboard.press("Control+Alt+b");
    await expect(details).toBeHidden();
    await file.tap();
    await expect(file).toHaveAttribute("aria-expanded", "true");
    await page.getByRole("button", { name: "Front", exact: true }).tap();
    await page.keyboard.press("Escape");
    await expect(file).toBeFocused();
    await expect(file).toHaveAttribute("aria-expanded", "false");
    await expect(details).toBeHidden();
    await file.press("Escape");
    await expect(details).toBeVisible();
    await expect(page).toHaveURL(/\/models\/1$/);
  });

  test("leaves rotation before navigating away from a phone preview", async ({ page }) => {
    await page.goto("/models/1");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    const rotate = preview.getByRole("button", { name: "Rotate preview" });
    const canvas = preview.locator("canvas").first();
    await expect(rotate).toBeVisible();
    const bounds = (await canvas.boundingBox())!;
    await page.touchscreen.tap(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
    await expect(rotate).toBeVisible();
    await rotate.tap();
    await preview.getByRole("button", { name: "Front", exact: true }).tap();
    await page.keyboard.press("Escape");
    await expect(rotate).toBeFocused();
    await expect(page).toHaveURL(/\/models\/1$/);
    await page.keyboard.press("Escape");
    await expect(page).toHaveURL((url) => url.pathname === "/");
  });

  test("keeps image selection separate from rotation in a narrow inspector", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.route("**/api/v1/models/1", async (route) => {
      const response = await route.fetch();
      const model = await response.json();
      await route.fulfill({
        response,
        json: { ...model, previews: { ...model.previews, cover_image_kind: "photo" } },
      });
    });
    await page.goto("/?c=maraio&type=all");
    const card = page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    await card.tap();
    const inspector = page.locator("#model-drawer");
    const images = inspector.getByRole("tab", { name: "Images", exact: true });
    const rotate = inspector.getByRole("button", { name: "Rotate preview" });
    await inspector.getByRole("tab", { name: "3D model" }).tap();
    await expect(rotate).toBeVisible();
    const tab = (await images.boundingBox())!;
    const button = (await rotate.boundingBox())!;
    expect(tab.height).toBeGreaterThanOrEqual(44);
    expect(button.y >= tab.y + tab.height || button.x >= tab.x + tab.width).toBe(true);
    await images.tap();
    await expect(images).toHaveAttribute("aria-selected", "true");
    await inspector.getByRole("tab", { name: "3D model" }).tap();
    await rotate.tap();
    await page.keyboard.press("Escape");
    await expect(rotate).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(card).toBeFocused();
  });

  test("opens a source directly from the phone inspector file list", async ({ page }) => {
    await page.goto("/?c=maraio&type=all");
    const card = page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    await card.tap();
    const inspector = page.locator("#model-drawer");
    const preview = inspector.getByRole("region", { name: "Preview", exact: true });
    const open = inspector.getByRole("button", { name: /Open in viewer .*\.stl/ });
    const download = inspector.getByRole("button", { name: /Download .*\.stl/ });
    await expect(download).toBeVisible();
    await expect(open).toBeVisible();
    await page.setViewportSize({ width: 320, height: 568 });
    const handle = inspector.getByRole("separator", { name: "Resize preview", exact: true });
    const handleBox = (await handle.boundingBox())!;
    expect(handleBox.height).toBeGreaterThanOrEqual(44);
    expect(handleBox.width).toBeLessThan(160);
    const originalHeight = Number(await handle.getAttribute("aria-valuenow"));
    await handle.press("ArrowDown");
    await expect(handle).toHaveAttribute("aria-valuenow", String(originalHeight + 16));
    const targets = await inspector
      .locator("button:visible, a:visible, select:visible")
      .evaluateAll((items) =>
        items.map((item) => {
          const box = item.getBoundingClientRect();
          return Math.min(box.width, box.height);
        }),
      );
    expect(Math.min(...targets)).toBeGreaterThanOrEqual(44);
    await download.tap({ trial: true });
    await open.tap();
    await expect(preview).toBeFocused();
    await expect(preview).toBeInViewport({ ratio: 1 });
    await expect(preview.getByRole("button", { name: "Rotate preview" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(card).toBeFocused();
  });

  test("keeps the failed toolpath retry accessible on a phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/files/2/toolpath", (route) =>
      route.fulfill({ status: 410, json: { detail: "file_blob_unavailable" } }),
    );
    await page.goto("/models/1");
    await page.getByRole("button", { name: "G-code", exact: true }).tap();
    const alert = page.getByRole("alert").filter({ hasText: "archivo de origen" });
    const retry = alert.getByRole("button", { name: "Volver a intentar la vista previa" });
    await retry.scrollIntoViewIfNeeded();
    const repeated = page.waitForResponse(
      (response) => response.url().endsWith("/files/2/toolpath") && response.status() === 410,
    );
    await retry.press("Enter");
    await repeated;
    await expect(retry).toBeFocused();
    await expect(retry).toBeInViewport({ ratio: 1 });
    expect((await retry.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await page.setViewportSize({ width: 320, height: 568 });
    await retry.scrollIntoViewIfNeeded();
    await expect(retry).toBeInViewport({ ratio: 1 });
    expect(await alert.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });

  test("recovers a toolpath beside the tablet collections pane", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
    const source = "**/api/v1/files/2/toolpath";
    await page.route(source, (route) =>
      route.fulfill({ status: 410, json: { detail: "file_blob_unavailable" } }),
    );
    await page.goto("/models/1");
    await expect(page.getByRole("complementary", { name: "Library" })).toBeInViewport();
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    await preview.getByRole("button", { name: "G-code", exact: true }).tap();
    const retry = preview.getByRole("button", { name: "Try preview again" });
    await expect(retry).toBeInViewport({ ratio: 1 });
    const gcode = await readFile(
      new URL("../../../backend/tests/fixtures/bgcode/prusaslicer.gcode", import.meta.url),
    );
    await page.route(source, (route) => route.fulfill({ contentType: "text/plain", body: gcode }));
    await retry.tap();
    const canvas = preview.locator("canvas");
    await expect(canvas).toBeInViewport({ ratio: 1 });
    const current = preview.getByRole("slider", { name: "Current layer" });
    await expect(current).toHaveValue("30");
    await expect
      .poll(() => preview.evaluate((node) => node.getAnimations({ subtree: true }).length))
      .toBe(0);
    await preview.getByRole("button", { name: "Previous layer" }).tap();
    await expect(current).toHaveValue("29");
    await page.setViewportSize({ width: 1024, height: 768 });
    await expect(current).toHaveValue("29");
    const controls = preview.getByRole("complementary", { name: "Toolpath controls" });
    const heights = await controls
      .locator("button:visible, input:visible, select:visible")
      .evaluateAll((items) => items.map((item) => item.getBoundingClientRect().height));
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(44);
    await preview.getByRole("button", { name: "Next layer" }).tap();
    await expect(current).toHaveValue("30");
  });

  test("keeps keyboard navigation out of the covered phone Library", async ({ page }) => {
    await page.goto("/?c=maraio&type=all");
    const card = page
      .getByRole("main")
      .getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    await card.tap();
    const inspector = page.locator("#model-drawer");
    const title = inspector.getByRole("heading", {
      name: "skadis kitchen-roll screw",
      exact: true,
    });
    await expect(title).toBeFocused();
    const position = await page.locator("main").evaluate((el) => el.scrollTop);
    await page.keyboard.press("Shift+Tab");
    await expect(inspector.getByRole("button", { name: "Close details" })).toBeFocused();
    expect(await page.locator("main").evaluate((el) => el.scrollTop)).toBe(position);
    await card.focus();
    await expect(card).not.toBeFocused();
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await card.focus();
    await expect(card).toBeFocused();
    await page.setViewportSize(PIXEL_9.viewport);
    await expect(title).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(card).toBeFocused();
    await expect(card).toBeInViewport();
  });
});

test.describe("Library details", () => {
  test("keeps the filename hint with the Spanish phone upload field", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/?type=all&upload=1");
    const dialog = page.getByRole("dialog", { name: "Subir modelo" });
    const field = dialog.getByRole("textbox", { name: "Nombre del modelo", exact: true });
    await field.scrollIntoViewIfNeeded();
    await expect(field).toBeInViewport({ ratio: 1 });
    expect(await dialog.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    await expect(field).toHaveAccessibleDescription(
      "Si se deja vacío, se usa el nombre del archivo",
    );
    await field.fill("Soporte");
    await expect(field).toHaveValue("Soporte");
    const upload = dialog.getByRole("button", { name: "Subir a la biblioteca" });
    await upload.scrollIntoViewIfNeeded();
    await expect(upload).toBeInViewport({ ratio: 1 });
    const cancel = dialog.getByRole("button", { name: "Cancelar" });
    await expect(cancel).toBeInViewport({ ratio: 1 });
    expect((await upload.boundingBox())!.y).toBeCloseTo((await cancel.boundingBox())!.y, 0);
  });

  test("shows the full upload safety note on tablets", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/?type=all&upload=1");
    const note = page.getByText(/verify G-code safety/);
    await expect(note).toBeInViewport({ ratio: 1 });
    expect(await note.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
  });

  test("scrolls through the upload form on a short phone", async ({ page }) => {
    await page.setViewportSize({ width: 568, height: 320 });
    await page.goto("/?type=all&upload=1");
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    const name = dialog.getByRole("textbox", { name: "Model name", exact: true });
    await name.scrollIntoViewIfNeeded();
    await expect(name).toBeInViewport({ ratio: 1 });
    await dialog.getByRole("button", { name: "Cancel" }).scrollIntoViewIfNeeded();
    await expect(dialog.getByText(/verify G-code safety/)).toBeInViewport({ ratio: 1 });
    expect(await dialog.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("keeps a model's property actions inside the phone inspector", async ({ page }) => {
    const model = aModel({ description: null, source_url: null });
    await page.route("**/api/v1/models/1", (route) => route.fulfill({ json: model }));
    await page.route("**/api/v1/models/1/provenance", (route) =>
      route.fulfill({
        json: { edit_epoch: model.edit_epoch, edit_version: model.edit_version, sources: [] },
      }),
    );
    await page.goto("/models/1");
    for (const name of ["Add description", "Add source link"]) {
      const action = page.getByRole("button", { name, exact: true });
      await expect(action).toBeVisible();
      const bounds = (await action.boundingBox())!;
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(320);
      expect(bounds.height).toBeGreaterThanOrEqual(44);
    }
  });

  test("keeps a document title readable above its actions", async ({ page }) => {
    const document: DocumentRead = {
      id: 3,
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 1,
      name: "Assembly notes",
      kind: "markdown",
      collection: "parts",
      collection_id: 1,
      model_visibility: "direct",
      multipart_model_id: null,
      model_id: null,
      filename: null,
      effective_role: "edit",
      updated_at: "2026-01-01T00:00:00Z",
      body: "# Notes",
    };
    await page.route("**/api/v1/documents/3", (route) => route.fulfill({ json: document }));
    await page.goto("/documents/3");
    const title = page.getByRole("heading", { name: "Assembly notes" });
    await expect(title).toBeVisible();
    expect(
      await title.evaluate((el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
    ).toBeLessThanOrEqual(2);
    await expect(page.getByRole("heading", { name: "Notes", exact: true })).toBeInViewport({
      ratio: 1,
    });
  });

  test("fits build quantities beside the tablet sidebar", async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await page.route("**/api/v1/multipart-builds/1", (route) => route.fulfill({ json: aBuild() }));
    await page.goto("/builds/1");
    const waiting = page.getByText("Awaiting confirmation", { exact: true });
    await expect(waiting).toBeVisible();
    expect(await waiting.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const printer = page.getByRole("combobox", { name: "Printer", exact: true });
    expect(await printer.evaluate((el) => el.clientWidth)).toBeGreaterThan(150);
  });

  test("keeps model history actions reachable in landscape", async ({ page }) => {
    await page.setViewportSize({ width: 568, height: 320 });
    await page.goto("/models/1?tab=history");
    const record = page.getByRole("button", { name: "Record result" });
    await record.scrollIntoViewIfNeeded();
    await expect(record).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("heading", { level: 1 })).not.toBeInViewport();
    await page.setViewportSize({ width: 320, height: 568 });
    await record.scrollIntoViewIfNeeded();
    await expect(record).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: "Import from printer" })).toBeInViewport({
      ratio: 1,
    });
  });

  test("shows the plate estimate without clipping", async ({ page }) => {
    await page.goto("/models/1?tab=settings");
    const table = page.getByRole("table", { name: "Plate estimates" });
    await table.scrollIntoViewIfNeeded();
    await expect(table).toBeInViewport({ ratio: 1 });
    const plate = table.getByRole("row", { name: "Plate 01" });
    const name = plate.getByRole("rowheader");
    const time = plate.getByRole("cell").first();
    expect((await time.boundingBox())!.y).toBeGreaterThan((await name.boundingBox())!.y);
    expect(
      await plate
        .getByRole("cell")
        .evaluateAll((cells) => cells.every((cell) => cell.scrollWidth <= cell.clientWidth + 1)),
    ).toBe(true);
  });

  test("scrolls to the end of Library documents", async ({ page }) => {
    await page.goto("/?v=docs");
    const section = page.getByRole("region", { name: "Documents", exact: true });
    await expect(section).toBeVisible();
    expect(await section.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(
      1,
    );
  });

  test("keeps the model inspector above phone navigation", async ({ page }) => {
    await page.goto("/?c=maraio&type=all");
    await page
      .getByRole("main")
      .getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true })
      .click();
    const inspector = page.locator("#model-drawer");
    await expect(inspector.getByRole("region", { name: "Preview", exact: true })).toBeVisible();
    const nav = page.getByRole("navigation", { name: "Navigation" });
    await expect(nav).toBeInViewport({ ratio: 1 });
    await expect
      .poll(async () => {
        const drawerBox = await inspector.boundingBox();
        return drawerBox!.y + drawerBox!.height;
      })
      .toBeCloseTo((await nav.boundingBox())!.y, 0);
  });
});
