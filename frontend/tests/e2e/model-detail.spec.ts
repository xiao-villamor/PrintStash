/*
 * The model detail route, assembled — every tab, dialog and panel on one page.
 *
 * Against a mocked API this cannot prove the data is right, and that is not what
 * breaks. What breaks is the page: a route that 404s after a router change, a
 * details sidebar that forgets its width, a send dialog that outgrew its space,
 * a tab strip that overflows, a file picker that lost its labels. Each is a
 * property of the whole page and none of them need a real server to see.
 *
 * Two rows are about safety rather than layout. The source cover is private, so
 * it must load through the authenticated route rather than as a public URL; and
 * the print-history panel offers a download only for evidence we actually hold —
 * exact, partial and basic look alike in the DOM and mean different things.
 *
 * The minimum-width row exists because the details panel is resizable: readable
 * at the default width and unreadable at the smallest one is a bug users hit by
 * dragging, and nothing else would catch it.
 */
import { selectModelDetailTab } from "../model-detail-navigation";
import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { collectPageProblems, useMockApi } from "./_setup";
import { collapseNavigationSidebar } from "../e2e-real/util";
import type { ModelRead } from "../../src/types/models";
import {
  aDerivative,
  aMetadata,
  aModel,
  aPrinter,
  aRevision,
  aTag,
} from "../../src/test-support/factories";

useMockApi();

async function openToolpath(page: Page) {
  const gcode = await readFile(
    new URL("../../../backend/tests/fixtures/real_orca_ender3_benchy.gcode", import.meta.url),
    "utf8",
  );
  await page.route("**/api/v1/files/2/toolpath", (route) =>
    route.fulfill({ contentType: "text/plain", body: gcode }),
  );
  await page.goto("/models/1");
  const preview = page.getByRole("region", { name: "Preview", exact: true });
  await preview.getByRole("button", { name: "G-code", exact: true }).click();
  await expect(preview.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
  return preview;
}

test.describe("model detail route", () => {
  test("aligns Print navigation with its revision actions", async ({ page }, testInfo) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    const sidebar = page.getByTestId("model-detail-sidebar");
    await sidebar.getByRole("tab", { name: /^Print\b/ }).click();
    await sidebar.getByRole("button", { name: "Revisions", exact: true }).click();
    const tabs = (await sidebar.getByRole("tablist").boundingBox())!;
    const prepare = (await sidebar.getByRole("button", { name: "Prepare print" }).boundingBox())!;
    const add = (await sidebar.getByRole("button", { name: "Add revision" }).boundingBox())!;
    const rows = (await sidebar
      .getByRole("list", { name: "Revisions", exact: true })
      .locator("..")
      .boundingBox())!;
    const sections = (await sidebar.locator(".model-detail-print-tabs nav").boundingBox())!;
    expect(tabs.x).toBeCloseTo(rows.x, 0);
    expect(sections.x).toBeCloseTo(rows.x, 0);
    expect(prepare.x + prepare.width).toBeCloseTo(tabs.x + tabs.width, 0);
    expect(add.x + add.width).toBeCloseTo(tabs.x + tabs.width, 0);
    expect(tabs.height).toBeLessThan(48);
    await sidebar.screenshot({ path: testInfo.outputPath("aligned-print-controls.png") });
  });

  test("keeps model attachments readable beside their actions", async ({ page }, testInfo) => {
    const attachment = {
      id: 3,
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 1,
      name: "Assembly guide",
      kind: "markdown",
      collection: "maraio",
      collection_id: 1,
      multipart_model_id: null,
      model_id: 1,
      filename: null,
      effective_role: "admin",
      updated_at: "2026-11-01T00:00:00Z",
    };
    await page.emulateMedia({ colorScheme: "dark" });
    await page.route("**/api/v1/documents?**", (route) =>
      route.fulfill({
        json: [
          attachment,
          { ...attachment, id: 4, name: "Datasheet", kind: "pdf", filename: "datasheet.pdf" },
        ],
      }),
    );
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    const sidebar = page.getByTestId("model-detail-sidebar");
    await sidebar.getByRole("tab", { name: "Documentation", exact: true }).click();
    const documents = sidebar.getByRole("region", { name: "Attachments · 2" });
    const header = (await documents.getByRole("button", { name: "Add attachment" }).boundingBox())!;
    const link = documents.getByRole("link", { name: /Assembly guide/ });
    const row = (await link.locator("..").boundingBox())!;
    const remove = documents.getByRole("button", { name: "Delete Assembly guide" });
    const action = (await remove.boundingBox())!;
    expect(row.y - header.y - header.height).toBeGreaterThanOrEqual(16);
    expect(row.height).toBeGreaterThanOrEqual(72);
    expect(action.x + action.width).toBeLessThanOrEqual(row.x + row.width - 16);
    await sidebar.screenshot({ path: testInfo.outputPath("model-attachments.png") });
    await remove.click();
    await expect(page.getByRole("dialog", { name: "Delete document?" })).toContainText(
      "Assembly guide",
    );
  });

  test("keeps tag suggestions reachable in a short details editor", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 650 });
    await page.route("**/api/v1/tags", (route) =>
      route.fulfill({ json: [aTag({ name: "Short-editor tag" })] }),
    );
    await page.goto("/models/1");
    await page
      .getByRole("button", { name: "Edit details", description: "Edit details", exact: true })
      .click();
    const editor = page.getByRole("dialog", { name: "Edit Model details" });
    const search = editor.getByRole("combobox", { name: "Model tags" });
    await search.fill("short-editor");
    const option = editor.getByRole("option", { name: /^Short-editor tag/ });
    await option.scrollIntoViewIfNeeded();
    await expect(option).toBeInViewport({ ratio: 0.95 });
    await option.click();
    await expect(editor.getByRole("button", { name: "Remove Short-editor tag" })).toBeVisible();
  });

  test("aligns the collection picker chevron with its path", async ({ page }) => {
    const collectionLabel = "Parts/Brackets";
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({ id: 1, collection: "parts/brackets", collection_label: collectionLabel }),
      }),
    );
    await page.goto("/models/1");
    await page
      .getByRole("button", { name: "Edit details", description: "Edit details", exact: true })
      .click();
    const editor = page.getByRole("dialog", { name: "Edit Model details" });
    const collection = editor.getByRole("button", { name: collectionLabel, exact: true });
    const offset = await collection.evaluate((element) => {
      const path = element.querySelector("span[title]")?.getBoundingClientRect();
      const icon = element.querySelector("svg")?.getBoundingClientRect();
      if (!path || !icon) throw new Error("Missing collection path or chevron");
      return Math.abs(icon.y + icon.height / 2 - path.y - path.height / 2);
    });
    expect(offset).toBeLessThanOrEqual(1);
  });

  test("keeps the details save button clear of overlays", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/models/1");
    await page
      .getByRole("button", { name: "Edit details", description: "Edit details", exact: true })
      .click();
    const editor = page.getByRole("dialog", { name: "Edit Model details" });
    const save = editor.getByRole("button", { name: "Save changes", exact: true });
    await expect(save).toBeEnabled();
    await expect
      .poll(() =>
        save.evaluate((element) => {
          const { left, right, top, bottom } = element.getBoundingClientRect();
          const midY = (top + bottom) / 2;
          return [left + 8, (left + right) / 2, right - 8].every((x) =>
            element.contains(document.elementFromPoint(x, midY)),
          );
        }),
      )
      .toBe(true);
  });

  test("renders prototype card actions outside the navigation link", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/");
    const link = page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    const card = link.locator("xpath=ancestor::article");
    await expect(card.getByText("Rev 1", { exact: true })).toBeVisible();
    const thumbnail = link.getByRole("img", { name: "skadis_kitchen-roll_screw", exact: true });
    await expect(thumbnail).toBeVisible();
    const thumbnailScale = await thumbnail.evaluate(
      (image) =>
        image.getBoundingClientRect().width / image.parentElement!.getBoundingClientRect().width,
    );
    expect(thumbnailScale).toBeGreaterThanOrEqual(0.8);
    await expect(card.locator(".library-card-revision-line")).toHaveAttribute(
      "title",
      /OK 2× on ender/,
    );
    const print = card.getByRole("button", { name: "Print Rev 1", exact: true });
    const download = card.getByRole("button", { name: "Download Rev 1", exact: true });
    const printBox = await print.boundingBox();
    const downloadBox = await download.boundingBox();
    expect(printBox?.width).toBe(28);
    expect(downloadBox?.y).toBe(printBox?.y);
    expect(await print.evaluate((button) => button.closest("a"))).toBeNull();
    await expect(card.getByText("On printer", { exact: true })).toHaveCount(0);
    await card.hover();
    await print.click();
    await expect(
      page.getByRole("dialog", { name: "Send Rev 1 to printer", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    const completed = page.waitForEvent("download");
    await download.click();
    expect((await completed).suggestedFilename()).toMatch(/\.gcode$/);
    await expect(page).toHaveURL((url) => url.pathname === "/");
    await link.focus();
    await page.keyboard.press("Shift+F10");
    await expect(
      page.getByRole("menuitem", { name: "Edit tags for skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(link).toBeFocused();
    expect(problems).toEqual([]);
  });

  test("keeps detail header actions accessible by name", async ({ page }) => {
    await page.goto("/models/1");
    const title = page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true });
    const header = title.locator("xpath=ancestor::header");
    await expect(
      header.getByRole("button", {
        name: "Add skadis_kitchen-roll_screw to favorites",
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      header.getByRole("button", { name: "More model actions", exact: true }),
    ).toBeVisible();
    await expect(
      header.getByRole("button", {
        name: "Add skadis_kitchen-roll_screw to favorites",
        exact: true,
      }),
    ).toHaveAttribute("aria-pressed", "false");
    const rename = header.getByRole("button", {
      name: "Rename skadis_kitchen-roll_screw",
      exact: true,
    });
    await rename.focus();
    await page.keyboard.press("Shift+F10");
    await expect(page.getByRole("menu", { name: "Model actions", exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(rename).toBeFocused();
  });

  test("fits long text into the model details workflow at narrow widths", async ({ page }) => {
    const name = "Workshop bracket ".repeat(12).trim();
    const label = "ContinuousRevisionIdentifier".repeat(4);
    const notes = "ContinuousRevisionNote".repeat(6);
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          id: 1,
          name,
          files: [
            aRevision({ id: 2, gcode_revision_number: 1, revision_label: "15% infill" }),
            aRevision({
              id: 3,
              version: 3,
              gcode_revision_number: 2,
              revision_label: label,
              revision_notes: notes,
              is_recommended: true,
              metadata: aMetadata({ estimated_time_s: 4320, layer_height_mm: 0.2 }),
            }),
          ],
        }),
      }),
    );
    await page.setViewportSize({ width: 800, height: 650 });
    await page.goto("/");
    await page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true }).click();
    const inspector = page.locator("#model-drawer");
    const inspectorTitle = inspector.getByRole("heading", { name, exact: true });
    await expect(inspectorTitle).toBeVisible();
    await expect(inspectorTitle).toHaveAttribute("title", name);
    await expect
      .poll(() =>
        inspectorTitle.evaluate((element) =>
          Math.round(
            element.clientHeight / Number.parseFloat(getComputedStyle(element).lineHeight),
          ),
        ),
      )
      .toBe(2);
    await expect(inspector.getByRole("link", { name: "Open page", exact: true })).toBeVisible();
    await page.goto("/models/1?tab=revisions");
    const heading = page.getByRole("heading", { level: 1, name, exact: true });
    await expect(heading).toBeVisible();
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "false") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "true");
    for (const viewport of [
      { width: 800, height: 650 },
      { width: 770, height: 630 },
    ]) {
      await page.setViewportSize(viewport);
      await expect.poll(async () => (await heading.boundingBox())?.width ?? 0).toBeGreaterThan(260);
    }

    await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    const row = page.getByRole("button", { name: new RegExp(label) });
    await row.click();
    await expect(page.getByRole("heading", { name: "Rev 2", exact: true })).toBeVisible();
    const revisionNotes = page.getByText(notes, { exact: true });
    await expect(revisionNotes).toBeVisible();
    for (const text of [row.getByText(label, { exact: true }), revisionNotes]) {
      await expect
        .poll(() =>
          text.evaluate((element) => {
            const panel = element.closest('[role="tabpanel"]')!;
            return element.getBoundingClientRect().right - panel.getBoundingClientRect().right;
          }),
        )
        .toBeLessThanOrEqual(1);
    }
    await expect(row).toHaveAttribute("aria-pressed", "true");
    const revision = await row.boundingBox();
    expect(revision).not.toBeNull();
    expect(revision!.x + revision!.width).toBeLessThanOrEqual(770);

    await page.getByRole("button", { name: "Add revision", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Add G-code revision" });
    const filename = `WorkshopBracket${"AlignmentGuide".repeat(13)}.gcode`;
    await dialog.locator('input[type="file"]').setInputFiles({
      name: filename,
      mimeType: "text/plain",
      buffer: Buffer.from("; generated by test\n"),
    });
    await expect
      .poll(() =>
        dialog.getByText(filename, { exact: true }).evaluate((element) => {
          return element.scrollWidth - element.clientWidth;
        }),
      )
      .toBeLessThanOrEqual(1);
  });

  test("keeps G-code controls clear of the camera dock in a short window", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 600 });
    const preview = await openToolpath(page);
    const controls = preview.getByRole("complementary", { name: "Toolpath controls" });
    const viewport = preview.locator(".toolpath-viewport");
    const fit = preview.getByRole("button", { name: "Fit to view", exact: true });
    const sidebar = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(controls.getByRole("spinbutton", { name: "Layer number" })).toBeVisible();

    for (const expanded of [false, true]) {
      if ((await sidebar.getAttribute("aria-expanded")) !== String(expanded)) {
        await sidebar.click();
      }
      await expect
        .poll(async () => {
          const sidebarBox = (await controls.boundingBox())!;
          const viewportBox = (await viewport.boundingBox())!;
          const dockBox = (await preview.locator(".detail-viewer-dock").boundingBox())!;
          return (
            Math.max(sidebarBox.y + sidebarBox.height, viewportBox.y + viewportBox.height) -
            dockBox.y
          );
        })
        .toBeLessThanOrEqual(1);
      await fit.click({ trial: true });
    }
  });

  test("downloads a rendered toolpath capture", async ({ page }) => {
    const preview = await openToolpath(page);
    const completed = page.waitForEvent("download");

    await preview.getByRole("button", { name: "Screenshot", exact: true }).click();

    const download = await completed;
    expect(download.suggestedFilename()).toMatch(/\.png$/);
    const path = await download.path();
    expect(path).not.toBeNull();
    const image = await readFile(path!);
    expect(image.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
    expect(image.length).toBeGreaterThan(1000);
  });

  test("hides one slicer feature of the rendered toolpath", async ({ page }) => {
    const gcode = await readFile(
      new URL("../../../backend/tests/fixtures/real_orca_ender3_benchy.gcode", import.meta.url),
      "utf8",
    );
    await page.route("**/api/v1/files/2/toolpath", (route) =>
      route.fulfill({ contentType: "text/plain", body: gcode }),
    );
    await page.goto("/models/1");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    const toolpath = preview.getByRole("button", { name: "G-code", exact: true });
    // A cold dev server can still be hydrating the preview when it first shows.
    await expect(async () => {
      await toolpath.click();
      await expect(toolpath).toHaveAttribute("aria-pressed", "true", { timeout: 1000 });
    }).toPass();
    const features = preview.getByRole("region", { name: "Features", exact: true });
    await expect(features.getByRole("button", { name: "Outer wall", exact: true })).toBeVisible();
    // This fixture prints walls only.
    await expect(features.getByRole("button", { name: "Inner wall", exact: true })).toBeVisible();
    const canvas = preview.locator("canvas");
    const all = await canvas.screenshot();

    await features.getByRole("button", { name: "Outer wall", exact: true }).click();
    await expect.poll(async () => (await canvas.screenshot()).equals(all)).toBe(false);

    await features.getByRole("button", { name: "Show all", exact: true }).click();
    await expect.poll(async () => (await canvas.screenshot()).equals(all)).toBe(true);
  });

  test("changes the rendered toolpath camera to the top view", async ({ page }) => {
    const preview = await openToolpath(page);
    const canvas = preview.locator("canvas");
    const before = await canvas.screenshot();
    const top = preview.getByRole("button", { name: "Top", exact: true });

    await top.click();

    await expect(top).toHaveAttribute("aria-pressed", "true");
    await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(false);
  });

  test("keeps the chosen toolpath camera while scrubbing layers", async ({ page }) => {
    const preview = await openToolpath(page);
    const canvas = preview.locator("canvas");
    const isometric = await canvas.screenshot();
    const topView = preview.getByRole("button", { name: "Top", exact: true });
    await topView.click();
    await expect.poll(async () => (await canvas.screenshot()).equals(isometric)).toBe(false);
    const slider = preview.getByRole("slider", { name: "Current layer" });
    const last = await slider.getAttribute("max");
    const top = await canvas.screenshot();

    // A re-render used to re-apply the starting camera position.
    await slider.fill("0");
    await slider.fill(last!);

    await expect.poll(async () => (await canvas.screenshot()).equals(top)).toBe(true);
    await expect(topView).toHaveAttribute("aria-pressed", "true");
  });

  test("restores the isometric fit after isolating a toolpath layer", async ({ page }) => {
    const preview = await openToolpath(page);
    const canvas = preview.locator("canvas");
    const all = await canvas.screenshot();

    await preview.getByRole("button", { name: "Previous layer", exact: true }).click();
    await preview.getByRole("button", { name: "This layer", exact: true }).click();
    await expect(preview.getByRole("button", { name: "This layer", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect.poll(async () => (await canvas.screenshot()).equals(all)).toBe(false);

    await preview.getByRole("button", { name: "Top", exact: true }).click();
    await preview.getByRole("button", { name: "Fit to view", exact: true }).click();
    await expect(preview.getByRole("button", { name: "Isometric", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  test("toggles the details panel from a focused search field", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto("/");
    await page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("link", { name: "Search", exact: true })
      .click();
    await page
      .getByRole("main")
      .getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true })
      .click();
    const details = page.locator("#model-drawer");
    await expect(details).toBeVisible();
    const search = page.getByRole("searchbox", { name: "Search library", exact: true });
    await search.focus();
    await expect(search).toBeFocused();
    await page.keyboard.press("Control+Alt+b");
    await expect(details).toBeHidden();
    await expect(search).toBeFocused();
    await page.keyboard.press("Control+Alt+b");
    await expect(details).toBeVisible();
  });

  test("opens the focused revision failure note from the keyboard", async ({ page }) => {
    await page.goto("/models/1");
    await page.getByRole("tab", { name: /^Print/ }).click();
    const revision = page
      .getByRole("list", { name: "Revisions", exact: true })
      .getByRole("button", { name: /^Rev 1\b/ });
    await revision.press("2");

    const record = page.getByRole("dialog", { name: "Record result" });
    await expect(record).toBeVisible();
    await expect(record.getByRole("radio", { name: "Failed", exact: true })).toBeChecked();
    await expect(record.getByRole("textbox", { name: "What went wrong" })).toBeFocused();
    await expect(record.getByRole("button", { name: "G-code Revision", exact: true })).toHaveText(
      /Rev 1/,
    );
  });

  for (const width of [320, 1920]) {
    test(`shows a current source access failure after processing succeeded at ${width}px`, async ({
      page,
    }, testInfo) => {
      await page.setViewportSize({ width, height: 1080 });
      const failedFile = aRevision({
        id: 7,
        file_type: "stl",
        original_filename: "linked-already-processed.stl",
        is_external: true,
      });
      const healthyFile = aRevision({
        id: 8,
        file_type: "stl",
        original_filename: "another-source.stl",
      });
      await page.route("**/api/v1/models/1", (route) =>
        route.fulfill({ json: aModel({ files: [failedFile, healthyFile] }) }),
      );
      await page.route(/\/api\/v1\/files\/[78]\/derivatives$/, (route) =>
        route.fulfill({
          json: [
            aDerivative({ kind: "thumbnail", state: "ready" }),
            aDerivative({ kind: "metadata", state: "ready" }),
          ],
        }),
      );
      let reads = 0;
      await page.route("**/api/v1/files/7/stl", (route) => {
        reads++;
        return route.fulfill({
          status: 409,
          json: { detail: "storage_authentication_failed" },
        });
      });
      await page.goto("/models/1");
      await expect(
        page
          .getByRole("region", { name: "Preview", exact: true })
          .getByText(/provider rejected authentication/),
      ).toBeVisible();
      // StrictMode may start an aborted read during mount. Opening Files
      // must reuse the observed failure without adding a storage read.
      const readsBeforeFiles = reads;
      const pane = page.getByTestId("model-detail-sidebar");
      await page.getByRole("tab", { name: /Files/ }).click();
      const card = pane.getByRole("article", { name: failedFile.original_filename });
      const message = card.getByText(/provider rejected authentication/);
      await expect(message).toBeVisible();
      await expect(
        pane
          .getByRole("article", { name: healthyFile.original_filename })
          .getByText(/provider rejected authentication/),
      ).toHaveCount(0);
      await card.evaluate((element) => element.scrollIntoView({ block: "center" }));
      const bounds = (await card.boundingBox())!;
      const text = (await message.boundingBox())!;
      expect(text.x).toBeGreaterThanOrEqual(bounds.x);
      expect(text.x + text.width).toBeLessThanOrEqual(bounds.x + bounds.width);
      expect(await card.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(
        true,
      );
      await card.screenshot({ path: testInfo.outputPath("processed-source-access-error.png") });
      expect(reads).toBe(readsBeforeFiles);
    });
  }

  for (const width of [320, 390, 1920]) {
    test(`keeps failed source controls inside the details panel at ${width}px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 1080 });
      const filename = "linked_source_with_a_long_unbroken_filename_for_a_detailed_model.3mf";
      const file = aRevision({
        id: 7,
        file_type: "3mf",
        original_filename: filename,
        is_external: true,
      });
      await page.route("**/api/v1/models/1", (route) =>
        route.fulfill({ json: aModel({ files: [file] }) }),
      );
      await page.route("**/api/v1/files/7/derivatives", (route) =>
        route.fulfill({
          json: (["metadata", "thumbnail", "viewer_stl"] as const).map((kind) =>
            aDerivative({
              kind,
              state: "failed",
              failure_reason: "storage_authentication_failed",
              retryable: true,
            }),
          ),
        }),
      );
      await page.route("**/api/v1/files/7/stl", (route) =>
        route.fulfill({ status: 422, json: { detail: "storage_authentication_failed" } }),
      );
      await page.goto("/models/1");
      const pane = page.getByTestId("model-detail-sidebar");
      if (width === 1920) {
        const resize = page.getByRole("separator", { name: "Resize details panel", exact: true });
        await resize.focus();
        await resize.press("Home");
        await expect.poll(async () => (await pane.boundingBox())!.width).toBeCloseTo(400, 0);
      }
      await page.getByRole("tab", { name: /Files/ }).click();
      const card = pane.getByRole("article", { name: filename });
      const explanation = card.getByRole("listitem").getByText(/provider rejected authentication/);
      await expect(explanation).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const download = card.getByRole("button", { name: "Download", exact: true });
      const headerBounds = await download.boundingBox();
      const explanationBounds = await explanation.boundingBox();
      expect(headerBounds).not.toBeNull();
      expect(explanationBounds).not.toBeNull();
      expect(explanationBounds!.y).toBeGreaterThanOrEqual(headerBounds!.y + headerBounds!.height);
      for (const control of [
        explanation,
        card.getByText(filename, { exact: true }),
        card.getByRole("button", { name: "Open in slicer", exact: true }),
        download,
        card.getByRole("button", { name: `Actions for ${filename}`, exact: true }),
        ...(await card.getByRole("button", { name: /^Retry / }).all()),
      ]) {
        await control.scrollIntoViewIfNeeded();
        const bounds = await control.boundingBox();
        const frame = await card.boundingBox();
        expect(bounds).not.toBeNull();
        expect(frame).not.toBeNull();
        expect(bounds!.x).toBeGreaterThanOrEqual(frame!.x);
        expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(frame!.x + frame!.width);
        expect(
          await control.evaluate((element) => element.scrollWidth <= element.clientWidth + 1),
        ).toBe(true);
      }
      await expect(card.getByRole("button", { name: /^Retry / })).toHaveCount(3);
      for (const retry of await card.getByRole("button", { name: /^Retry / }).all()) {
        const style = await retry.evaluate((element) => {
          const style = getComputedStyle(element);
          return { border: parseFloat(style.borderTopWidth), background: style.backgroundColor };
        });
        expect(style.border).toBeGreaterThan(0);
        expect(style.background).not.toBe("rgba(0, 0, 0, 0)");
      }
      await card.screenshot({ path: test.info().outputPath(`source-files-${width}.png`) });
      expect(await pane.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(
        true,
      );
    });
  }

  test("anchors the title editor without shifting header actions at 1080p", async ({ page }) => {
    await page.goto("/models/1");
    const title = page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true });
    const favorite = page.getByRole("button", {
      name: "Add skadis_kitchen-roll_screw to favorites",
      exact: true,
    });
    const actions = page.getByRole("button", { name: "More model actions", exact: true });
    const header = actions.locator("xpath=ancestor::header");
    const controls = [
      header.getByRole("button", { name: "Edit details", exact: true }),
      favorite,
      actions,
    ];
    await expect(title).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const originalHeader = await header.boundingBox();
    const originalActions = await Promise.all(controls.map((item) => item.boundingBox()));
    const titleBox = await title.boundingBox();

    await page.getByRole("button", { name: "Rename skadis_kitchen-roll_screw" }).click();
    const input = header.getByRole("textbox", { name: "Model name", exact: true });
    await expect(input).toBeFocused();
    await expect(input).toHaveValue("skadis_kitchen-roll_screw");
    await expect(page.getByPlaceholder("Optional description")).toHaveCount(0);
    const inputBox = await input.boundingBox();
    expect(titleBox).not.toBeNull();
    expect(inputBox).not.toBeNull();
    const textInset = await input.evaluate((element) => {
      const style = getComputedStyle(element);
      return parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft);
    });
    expect(Math.abs(inputBox!.x + textInset - titleBox!.x)).toBeLessThanOrEqual(1);
    expect(inputBox!.y).toBeLessThan(titleBox!.y + titleBox!.height);
    expect(inputBox!.y + inputBox!.height).toBeGreaterThan(titleBox!.y);
    expect(await header.boundingBox()).toEqual(originalHeader);
    for (const [index, action] of controls.entries()) {
      await expect(action).toBeVisible();
      await expect(action).toBeEnabled();
      expect(await action.boundingBox()).toEqual(originalActions[index]);
    }

    await actions.click();
    await expect(input).toHaveCount(0);
    await page.getByRole("menuitem", { name: "Share", exact: true }).click();
    await expect(
      page.getByRole("dialog", { name: "Share skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
  });

  test("keeps missing-name feedback inside the in-place title editor", async ({ page }) => {
    await page.goto("/models/1");
    const title = page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true });
    const header = page
      .getByRole("button", { name: "More model actions", exact: true })
      .locator("xpath=ancestor::header");
    await title.dblclick();
    const input = header.getByRole("textbox", { name: "Model name", exact: true });
    await input.fill("");
    await input.press("Enter");
    await expect(header.getByRole("alert")).toHaveText("Enter a name.");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(input).toBeFocused();
    await input.press("Escape");
    await expect(title).toBeVisible();
  });

  for (const width of [320, 390]) {
    test(`keeps the in-place title editor inside a ${width}px viewport`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.goto("/models/1");
      const rename = page.getByRole("button", { name: "Rename skadis_kitchen-roll_screw" });
      await rename.click();
      const input = page.getByRole("textbox", { name: "Model name", exact: true });
      await input.fill("A long model title that still needs reachable editing controls");
      await page.evaluate(() => document.fonts.ready);
      await expect(input).toBeInViewport();
      const bounds = await input.boundingBox();
      expect(bounds).not.toBeNull();
      expect(bounds!.x).toBeGreaterThanOrEqual(0);
      expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
      await expect(
        page.getByRole("button", {
          name: "Add skadis_kitchen-roll_screw to favorites",
          exact: true,
        }),
      ).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
      await input.press("Escape");
      await expect(input).toHaveCount(0);
      await expect(rename).toBeFocused();
      await expect(
        page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
      ).toBeVisible();
    });
  }

  for (const width of [320, 1280]) {
    test(`wraps the full nested collection path in model information at ${width}px`, async ({
      page,
    }) => {
      const leaf = "NestedCollection".repeat(20);
      const pathNames = ["PrintStash", "Organization", "Gridfinity", leaf];
      const collectionLabel = pathNames.join("/");
      await page.setViewportSize({ width, height: 900 });
      await page.route("**/api/v1/models/1", (route) =>
        route.fulfill({
          json: aModel({ id: 1, collection: collectionLabel, collection_label: collectionLabel }),
        }),
      );
      await page.goto("/models/1");
      const sidebar = page.getByRole("region", { name: "Model details" });
      const collection = sidebar.getByRole("link", { name: pathNames.join(" / "), exact: true });
      await expect(collection).toHaveAttribute(
        "href",
        `/?c=${encodeURIComponent(collectionLabel)}`,
      );
      const path = collection.getByText(leaf, { exact: true });
      await path.scrollIntoViewIfNeeded();

      const bounds = await sidebar.evaluate((element) => ({
        content: element.scrollWidth,
        width: element.clientWidth,
      }));
      const pathBounds = await path.evaluate((element) => ({
        content: element.scrollWidth,
        width: element.clientWidth,
        height: element.getBoundingClientRect().height,
        fontSize: Number.parseFloat(getComputedStyle(element).fontSize),
        lineHeight: Number.parseFloat(getComputedStyle(element).lineHeight),
      }));
      expect(bounds.content).toBeLessThanOrEqual(bounds.width + 1);
      expect(pathBounds.content).toBeLessThanOrEqual(pathBounds.width + 1);
      expect(pathBounds.fontSize).toBeGreaterThanOrEqual(14);
      expect(pathBounds.height).toBeGreaterThan(pathBounds.lineHeight * 2);
    });
  }

  test("keeps file navigation in the inspector tabs", async ({ page }) => {
    await page.goto("/models/1");
    const overview = page.getByRole("tabpanel", { name: "Overview" });
    await expect(overview.getByRole("heading", { name: "Model details" })).toBeVisible();
    await expect(
      overview.getByRole("button", { name: /^(Source files|G-code revisions) \(/ }),
    ).toHaveCount(0);
    await page.getByRole("tab", { name: /^Files/ }).click();
    await expect(page.getByRole("tabpanel", { name: "Files" })).toBeVisible();
    await page.getByRole("tab", { name: /^Print/ }).click();
    await expect(page.getByRole("tabpanel", { name: "Print" })).toBeVisible();
  });

  for (const { width, viewport, colorScheme } of [
    { width: 490, viewport: DESKTOP_CHROMIUM.viewport, colorScheme: "light" },
    { width: 734, viewport: DESKTOP_CHROMIUM.viewport, colorScheme: "dark" },
    { width: 734, viewport: { width: 2560, height: 1440 }, colorScheme: "dark" },
    { width: 400, viewport: { width: 2560, height: 1440 }, colorScheme: "light" },
    { width: 1100, viewport: { width: 2560, height: 1440 }, colorScheme: "light" },
  ] as const) {
    test(`uses the card width for a Model description at ${width}px on ${viewport.width}×${viewport.height}`, async ({
      page,
    }, testInfo) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      if (width === 734) {
        await page.addInitScript((preferredWidth) => {
          localStorage.setItem("ps-model-detail-inspector-preferred-width", String(preferredWidth));
        }, width);
      }
      const description = [
        "## Project Launch Checklist",
        "Preparing for a major release requires coordination across multiple teams. Follow these core steps to ensure a smooth rollout:",
        "- **Code Freeze:** Halt all non-critical feature development.\n- **QA Testing:** Verify all user flows and resolve high-priority bugs.\n- **Documentation:** Update user guides and internal API references.",
        "> Ensure all database backups are completed before deploying to production.",
        "Once verified, run `npm run deploy` to initiate the release.",
      ].join("\n\n");
      const model = aModel({ description });
      await page.route("**/api/v1/models/1", (route) => route.fulfill({ json: model }));
      await page.route("**/api/v1/models/1/provenance", (route) =>
        route.fulfill({
          json: { edit_epoch: model.edit_epoch, edit_version: model.edit_version, sources: [] },
        }),
      );
      await page.goto("/models/1");
      await collapseNavigationSidebar(page);
      const inspector = page.getByTestId("model-detail-sidebar");
      const resize = page.getByRole("separator", { name: "Resize details panel" });
      if (width === 400) await resize.press("Home");
      if (width === 1100) await resize.press("End");
      await expect(inspector).toHaveCSS("width", `${width}px`);
      const details = inspector.getByRole("region", { name: "Model details" });
      const label = details.getByText("Description", { exact: true });
      const prose = details.getByRole("heading", { name: "Project Launch Checklist" });
      await expect(prose).toBeVisible();
      await expect(inspector.getByRole("button", { name: "Add source link" })).toBeVisible();
      await label.scrollIntoViewIfNeeded();
      await page.screenshot({ path: testInfo.outputPath("model-description.png") });

      const labelBox = (await label.boundingBox())!;
      const proseBox = (await prose.boundingBox())!;
      const detailsBox = (await details.boundingBox())!;
      expect(proseBox.y).toBeGreaterThanOrEqual(labelBox.y + labelBox.height);
      expect(proseBox.x - detailsBox.x).toBeCloseTo(17, 0);
      const source = inspector.getByRole("region", { name: "Source and license" });
      const sourceBox = (await source.boundingBox())!;
      expect(sourceBox.width).toBeCloseTo(detailsBox.width, 0);
      expect(sourceBox.y).toBeGreaterThan(detailsBox.y + detailsBox.height);
      const paragraph = details.getByText(/^Preparing for a major release/);
      await expect(paragraph).toHaveCSS("font-size", "14px");
      const lineLimit = await prose.evaluate((heading) =>
        Number.parseFloat(getComputedStyle(heading.parentElement!.parentElement!).maxWidth),
      );
      expect(proseBox.width).toBeCloseTo(Math.min(detailsBox.width - 34, lineLimit), 0);
    });
  }

  test("keeps facts side by side when the description repeats the Model name", async ({ page }) => {
    const model = aModel({ name: "Assembly", description: "Assembly" });
    await page.route("**/api/v1/models/1", (route) => route.fulfill({ json: model }));
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    await page.getByRole("separator", { name: "Resize details panel" }).press("End");
    const details = page.getByRole("region", { name: "Model details", exact: true });
    const source = page.getByRole("region", { name: "Source and license", exact: true });
    await expect(details.getByRole("button", { name: "Add description" })).toBeVisible();
    const [detailsBox, sourceBox] = await Promise.all([
      details.boundingBox(),
      source.boundingBox(),
    ]);
    expect(sourceBox!.y).toBeCloseTo(detailsBox!.y, 0);
    expect(sourceBox!.x).toBeGreaterThan(detailsBox!.x + detailsBox!.width);
  });

  test("recovers a failed Model read without reloading the route", async ({ page }) => {
    let available = false;
    await page.route("**/api/v1/models/1", async (route) => {
      if (!available)
        await route.fulfill({ status: 503, json: { detail: "temporarily_unavailable" } });
      else await route.continue();
    });
    await page.goto("/models/1");
    await expect(page.getByText("Couldn’t load this model")).toBeVisible();
    available = true;

    await page.getByRole("button", { name: "Retry", exact: true }).click();

    await expect(
      page.getByRole("button", { name: "More model actions", exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Couldn’t load this model")).toHaveCount(0);
    await expect(page).toHaveURL((url) => url.pathname === "/models/1");
  });

  test("confirms an ambiguous Model save before retry", async ({ page }) => {
    let responseLost = false;
    let writes = 0;
    await page.route("**/api/v1/models/1", async (route) => {
      if (route.request().method() === "PATCH") {
        writes += 1;
        responseLost = true;
        await route.abort("failed");
        return;
      }
      const response = await route.fetch();
      // SAFETY: the mock API's Model detail fixture has the complete ModelRead contract.
      const model = (await response.json()) as ModelRead;
      await route.fulfill({
        json: {
          ...model,
          name: responseLost ? "Saved draft" : model.name,
          edit_version: responseLost ? 7 : 1,
        },
      });
    });
    await page.goto("/models/1");
    await page
      .getByRole("button", { name: "Edit details", description: "Edit details", exact: true })
      .click();
    await page.getByRole("textbox", { name: "Name" }).fill("Saved draft");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect(
      page.getByText("The save was not confirmed. Review the latest version before retrying."),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Save changes", exact: true })).toBeDisabled();

    await page.getByRole("button", { name: "Review latest version" }).click();
    await expect(page.getByRole("dialog", { name: "Latest saved version" })).toContainText(
      "Saved draft",
    );
    await page.getByRole("button", { name: "Use latest version" }).click();
    await page.getByRole("button", { name: "Cancel", exact: true }).click();

    await expect(page.getByRole("heading", { name: "Saved draft", exact: true })).toBeVisible();
    expect(writes).toBe(1);
  });

  test("reviews a conflicting Model before intentional retry", async ({ page }) => {
    let conflicted = false;
    let saved = false;
    const versions: (string | undefined)[] = [];
    await page.route("**/api/v1/models/1", async (route) => {
      if (route.request().method() === "PATCH") {
        versions.push(route.request().headers()["if-match"]);
        if (!conflicted) {
          conflicted = true;
          await route.fulfill({ status: 412, json: { detail: "edit_conflict" } });
          return;
        }
        saved = true;
      }
      const response = await route.fetch({ method: "GET" });
      // SAFETY: this route reads the repository's complete ModelRead mock fixture.
      const model = (await response.json()) as ModelRead;
      await route.fulfill({
        json: {
          ...model,
          name: saved ? "My browser draft" : conflicted ? "Other editor" : model.name,
          edit_version: saved ? 8 : conflicted ? 7 : 1,
        },
      });
    });
    await page.goto("/models/1");
    await page
      .getByRole("button", { name: "Edit details", description: "Edit details", exact: true })
      .click();
    await page.getByRole("textbox", { name: "Name" }).fill("My browser draft");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();

    await expect(page.getByRole("textbox", { name: "Name" })).toHaveValue("My browser draft");
    await expect(page.getByRole("button", { name: "Save changes", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: "Review latest version" }).click();
    await expect(page.getByRole("dialog", { name: "Latest saved version" })).toContainText(
      "Other editor",
    );
    expect(versions).toEqual(['"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
    await page.getByRole("button", { name: "Save my draft against this version" }).click();

    await expect(
      page.getByRole("heading", { name: "My browser draft", exact: true }),
    ).toBeVisible();
    expect(versions).toEqual([
      '"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"',
      '"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"',
    ]);
  });

  test("restores a trashed source within its original Model", async ({ page }) => {
    let removed = false;
    let original: ModelRead | null = null;
    const modelBody = () => {
      if (!original) throw new Error("Mock Model response has not loaded");
      const model = original;
      const files = model.files;
      return removed
        ? {
            ...model,
            files: files.filter((file) => file.id !== 1),
            trashed_source_files: [{ id: 1, original_filename: "skadis_kitchen-roll_screw.stl" }],
            thumbnail_url: null,
          }
        : { ...model, trashed_source_files: [] };
    };
    await page.route("**/api/v1/models/1", async (route) => {
      const response = await route.fetch();
      // SAFETY: the in-repository mock API returns the ModelRead fixture at this URL.
      original = (await response.json()) as ModelRead;
      await route.fulfill({ response, json: modelBody() });
    });
    await page.route("**/api/v1/models/1/files/1", async (route) => {
      expect(route.request().method()).toBe("DELETE");
      removed = true;
      await route.fulfill({ json: modelBody() });
    });
    await page.route("**/api/v1/models/1/files/1/restore", async (route) => {
      expect(route.request().method()).toBe("POST");
      removed = false;
      await route.fulfill({ json: modelBody() });
    });

    await page.goto("/models/1");
    await page.getByRole("tab", { name: /Files/ }).click();
    await page.getByRole("button", { name: "Actions for skadis_kitchen-roll_screw.stl" }).click();
    await page.getByRole("menuitem", { name: "Move to trash" }).click();
    await page
      .getByRole("dialog", { name: "Move source file to trash?" })
      .getByRole("button", { name: "Move to trash" })
      .click();

    await expect(
      page.getByText(
        "No source files for this Model. Revisions and print history remain available.",
      ),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "Trashed source files" })).toBeVisible();
    await page.reload();
    await page.getByRole("tab", { name: /Print/ }).click();
    await expect(
      page.getByText("skadis_kitchen-roll_screw_PLA_30m12s.gcode").first(),
    ).toBeVisible();
    await page.getByRole("tab", { name: /Files/ }).click();
    await page.getByRole("button", { name: "Restore" }).click();
    await expect(page.getByText("skadis_kitchen-roll_screw.stl").first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "Trashed source files" })).toHaveCount(0);
  });

  test("explains failed outputs by their cause instead of the network", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    // Native workers that could not start (issue #567) fail metadata and the
    // 3D preview together, with a code the reader should never see.
    await page.route("**/api/v1/files/1/derivatives", (route) =>
      route.fulfill({
        json: ["metadata", "viewer_stl"].map((kind) => ({
          kind,
          recipe_version: 1,
          state: "failed",
          attempts: 1,
          failure_reason: "worker_failed",
          updated_at: new Date().toISOString(),
          retryable: true,
        })),
      }),
    );

    await page.goto("/models/1");
    await page.getByRole("tab", { name: /Files/ }).click();

    await expect(page.getByText("Metadata, 3D preview failed")).toBeVisible();
    const failedFile = page
      .getByRole("listitem")
      .filter({ has: page.getByText("Metadata, 3D preview failed", { exact: true }) });
    await expect(failedFile.getByText(/stopped unexpectedly on the server/)).toHaveCount(1);
    await expect(page.getByText(/reaching the server/)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Retry 3D preview" })).toBeVisible();
    await failedFile.screenshot({ path: test.info().outputPath("derivative-failures.png") });
  });

  for (const width of [320, 390]) {
    test(`keeps a failed preview readable at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.route("**/api/v1/files/*/stl", (route) =>
        route.fulfill({ status: 422, json: { detail: "storage_authentication_failed" } }),
      );
      await page.goto("/models/1");
      const panel = page.getByRole("region", { name: "Preview", exact: true });
      const cause = panel.getByText(/provider rejected authentication/);
      await expect(cause).toBeVisible();
      await cause.scrollIntoViewIfNeeded();
      const labelBox = await panel
        .getByRole("heading", { name: "Model preview", exact: true })
        .locator("..")
        .boundingBox();
      const statusBox = await cause.boundingBox();
      expect(labelBox).not.toBeNull();
      expect(statusBox).not.toBeNull();
      expect(statusBox!.y).toBeGreaterThanOrEqual(labelBox!.y + labelBox!.height);
      expect(
        await cause.evaluate((element) => {
          const box = element.getBoundingClientRect();
          const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
          return hit === element || element.contains(hit);
        }),
      ).toBe(true);
      await expect(panel.getByRole("combobox", { name: "Display", exact: true })).toHaveCount(0);
      await expect(panel.getByRole("button", { name: "Fit to view", exact: true })).toBeDisabled();
      await expect(panel.getByRole("button", { name: "Zoom in", exact: true })).toBeDisabled();
      expect(
        await panel.evaluate((element) => element.scrollWidth <= element.clientWidth + 1),
      ).toBe(true);
      const panelBox = await panel.boundingBox();
      for (const content of [cause, ...(await panel.getByRole("button").all())]) {
        const box = await content.boundingBox();
        expect(box).not.toBeNull();
        expect(box!.y).toBeGreaterThanOrEqual(panelBox!.y);
        expect(box!.y + box!.height).toBeLessThanOrEqual(panelBox!.y + panelBox!.height);
      }
      await panel.screenshot({ path: test.info().outputPath(`failed-preview-${width}.png`) });
    });
  }

  test("keeps the preview toolbar above the canvas", async ({ page }) => {
    await page.goto("/models/1");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    const panel = page.getByRole("region", { name: "Preview", exact: true });
    const screenshot = panel.getByRole("button", { name: "Screenshot", exact: true });
    await expect(screenshot).toBeVisible();
    await expect(screenshot).toHaveText("");
    await expect(panel.getByRole("button", { name: "Expand", exact: true })).toHaveCount(0);
    await expect(panel.getByRole("combobox", { name: "Display" })).toHaveCount(0);

    const viewport = (await panel.locator(".detail-preview-canvas").boundingBox())!;
    const controls = (await panel.locator(".detail-viewer-commandbar").boundingBox())!;
    expect(controls.y + controls.height).toBeLessThanOrEqual(viewport.y + 1);
  });

  test("keeps long toolpath filenames on one line", async ({ page }, testInfo) => {
    const filename = `Shoe-Rack-${"Shelf-with-wall-mount-".repeat(7)}.gcode`;
    await page.emulateMedia({ colorScheme: "dark" });
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          files: [
            aRevision({ id: 1, file_type: "stl", original_filename: "shoe-rack.stl" }),
            aRevision({
              id: 2,
              file_type: "gcode",
              original_filename: filename,
              is_recommended: true,
            }),
            aRevision({ id: 3, file_type: "gcode", original_filename: "shoe-rack-alt.gcode" }),
          ],
        }),
      }),
    );
    const preview = await openToolpath(page);
    await collapseNavigationSidebar(page);
    const sidebar = preview.getByRole("complementary", { name: "Toolpath controls" });
    const picker = sidebar.getByRole("combobox", { name: "G-code file" });
    await expect(picker).toHaveAttribute("title", filename);
    await expect(picker).toHaveCSS("height", "36px");
    await expect(picker).toHaveCSS("white-space", "nowrap");
    const filenameLabel = picker.locator("..").locator(".truncate");
    expect(
      await filenameLabel.evaluate((element) => element.scrollWidth > element.clientWidth),
    ).toBe(true);
    expect(await sidebar.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(
      await sidebar.evaluate((element) => element.clientWidth + 1),
    );
    await expect(sidebar.getByRole("region", { name: "Features" })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("full-toolpath-sidebar.png") });
    await picker.selectOption("3");
    await expect(picker).toHaveAttribute("title", "shoe-rack-alt.gcode");
  });

  test("shows mesh overlays only for a ready 3D preview", async ({ page }) => {
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          files: [
            aRevision({
              id: 1,
              file_type: "stl",
              original_filename: "cube.stl",
              metadata: aMetadata({ bbox_x_mm: 10, bbox_y_mm: 20, bbox_z_mm: 30 }),
            }),
            aRevision({
              id: 2,
              file_type: "gcode",
              metadata: aMetadata({ bbox_x_mm: 10, bbox_y_mm: 20, bbox_z_mm: 30 }),
            }),
          ],
        }),
      }),
    );
    await page.route("**/api/v1/files/2/toolpath", (route) =>
      route.fulfill({ status: 202, json: { state: "queued" } }),
    );
    await page.goto("/models/1");
    const panel = page.getByRole("region", { name: "Preview", exact: true });
    await expect(panel.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
    await expect(panel.getByRole("button", { name: "Isometric", exact: true })).toBeVisible();
    await expect(panel.getByText("10×20×30 mm", { exact: true })).toBeVisible();
    const toolpath = panel.getByRole("button", { name: "G-code", exact: true });
    await toolpath.click();
    await expect(toolpath).toHaveAttribute("aria-pressed", "true");
    await expect(panel.getByText("10×20×30 mm", { exact: true })).toHaveCount(0);
    await panel.getByRole("button", { name: "3D model", exact: true }).click();
    await expect(panel.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
    await expect(panel.getByRole("button", { name: "Isometric", exact: true })).toBeVisible();
    await expect(panel.getByText("10×20×30 mm", { exact: true })).toBeVisible();
  });

  test("keeps viewer controls reachable inside the phone preview", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/models/1");

    const preview = page.getByRole("region", { name: "Preview", exact: true });
    await page.getByRole("button", { name: "Screenshot", exact: true }).waitFor();
    await expect(page.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
    const previewBox = await preview.boundingBox();
    const controls = [
      page.getByRole("button", { name: "Fit to view" }),
      page.getByRole("button", { name: "Screenshot" }),
      page.getByRole("button", { name: "Build plate grid" }),
      page.getByRole("button", { name: "Zoom in", exact: true }),
      page.getByRole("button", { name: "Zoom out", exact: true }),
      page.getByRole("button", { name: "Isometric", exact: true }),
    ];
    const controlBoxes = await Promise.all(controls.map((control) => control.boundingBox()));

    expect(previewBox).not.toBeNull();
    for (const box of controlBoxes) {
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(previewBox!.x);
      expect(box!.x + box!.width).toBeLessThanOrEqual(previewBox!.x + previewBox!.width);
      expect(box!.y).toBeGreaterThanOrEqual(previewBox!.y);
      expect(box!.y + box!.height).toBeLessThanOrEqual(previewBox!.y + previewBox!.height);
      expect(Math.min(box!.width, box!.height)).toBeGreaterThanOrEqual(44);
    }
  });

  test("keeps the viewing label clear of mode controls on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/models/1");

    await expect(page.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
    const viewingLabel = page
      .getByRole("heading", { name: "Model preview", exact: true })
      .locator("..");
    await expect(viewingLabel).toBeVisible();
    const modeControls = [
      page.getByRole("combobox", { name: "Screenshot resolution", exact: true }),
      page.getByRole("button", { name: "Zoom in", exact: true }),
      page.getByRole("button", { name: "Zoom out", exact: true }),
      page.getByRole("button", { name: "Isometric", exact: true }),
    ];
    const labelBox = await viewingLabel.boundingBox();
    const modeBoxes = await Promise.all(modeControls.map((control) => control.boundingBox()));

    expect(labelBox).not.toBeNull();
    for (const box of modeBoxes) {
      expect(box).not.toBeNull();
      const overlaps =
        labelBox!.x < box!.x + box!.width &&
        labelBox!.x + labelBox!.width > box!.x &&
        labelBox!.y < box!.y + box!.height &&
        labelBox!.y + labelBox!.height > box!.y;
      expect(overlaps).toBe(false);
    }
  });

  test("keeps a stable touch surface for the 3D preview", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/models/1");

    const preview = page.getByLabel("3D model preview");
    const previewBox = await preview.boundingBox();
    const touchAction = await preview.evaluate((canvas) => getComputedStyle(canvas).touchAction);

    expect(previewBox).not.toBeNull();
    expect(touchAction).toBe("none");
    expect(previewBox!.height).toBeGreaterThanOrEqual(300);
  });

  test("cached 3D preview clears its loading indicator", async ({ page }) => {
    const modelLink = page.getByRole("link", { name: /skadis_kitchen-roll_screw/ }).first();
    const preview = page.getByLabel("3D model preview");
    const loadingPreview = page.getByRole("status", { name: "Loading 3D preview" });

    await page.goto("/");
    await expect(page).toHaveURL(/\/\?type=all&sort=date-desc$/);
    const libraryUrl = page.url();
    await modelLink.click();
    await page.getByRole("link", { name: "Open page", exact: true }).click();
    await expect(page).toHaveURL((url) => url.pathname === "/models/1");
    await expect(preview).toBeVisible();
    await expect(loadingPreview).toHaveCount(0);

    await page.goBack();
    await expect(page).toHaveURL(libraryUrl);
    await modelLink.click();
    await page.getByRole("link", { name: "Open page", exact: true }).click();
    await expect(page).toHaveURL((url) => url.pathname === "/models/1");
    await expect(preview).toBeVisible();

    await expect(loadingPreview).toHaveCount(0);
  });

  test("model detail route renders data and hydrates printer integrations", async ({ page }) => {
    const problems = await collectPageProblems(page);

    await page.goto("/models/1");

    await expect(page.getByRole("heading", { name: "skadis_kitchen-roll_screw" })).toBeVisible();
    await expect(page.getByRole("link", { name: /source model/i })).toHaveAttribute(
      "href",
      /printables\.com\/model\/123-skadis-kitchen-roll-screw/,
    );
    await page.getByRole("tab", { name: /^Print/ }).click();
    await page.getByText("Print setup", { exact: true }).click();
    await expect(page.getByText("Creality Ender-3 V3 SE").first()).toBeVisible();
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const prepare = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await prepare.getByRole("button", { name: "Destination", exact: true }).click();
    const destinations = page.getByRole("dialog", { name: "Destination", exact: true });
    await expect(destinations.getByRole("option", { name: /^ender\b/i })).toBeVisible();
    await expect(page.getByText("This page could not be found")).toHaveCount(0);

    const html = await page.content();
    expect(html).not.toContain("NEXT_HTTP_ERROR_FALLBACK;404");
    expect(html).not.toContain('printerId":"$NaN');
    expect(problems).toEqual([]);
  });

  for (const colorScheme of ["light", "dark"] as const) {
    test(`Shelf spools for a four-colour plate in ${colorScheme} mode`, async ({
      page,
    }, testInfo) => {
      await page.emulateMedia({ colorScheme });
      if (colorScheme === "dark") await page.setViewportSize({ width: 390, height: 844 });
      const loaded = {
        key: "1",
        label: "Box slot 1",
        state: "loaded",
        spool_id: 12,
        spool_name: "Black",
        spool_filament_id: 12,
        material: "PETG",
        color_hex: "25272A",
        remaining_weight_g: 210,
      };
      const stock = [
        [27, 120, "888C90", 8, "Shelf 2"],
        [31, 700, "888C90", 8, "Shelf 1"],
        [18, 60, "888C90", 8, "Shelf 2"],
        [42, 185, "34769A", 9, "Shelf 3"],
      ] as const;
      const greyLoaded = {
        ...loaded,
        key: "2",
        label: "Box slot 2",
        spool_id: 27,
        spool_name: "Grey",
        spool_filament_id: 8,
        color_hex: "888C90",
        remaining_weight_g: 120,
      };
      let greyInBox = false;
      await page.route("**/api/v1/spoolman", (route) =>
        route.fulfill({ json: { enabled: true, connected: true } }),
      );
      await page.route("**/api/v1/spoolman/spools", (route) =>
        route.fulfill({
          json: stock.map(([id, remaining_weight, color_hex, filament_id, location]) => ({
            id,
            remaining_weight,
            color_hex,
            filament_id,
            location,
            material: "PETG",
            archived: false,
            filament_name: filament_id === 8 ? "Grey" : "Blue",
          })),
        }),
      );
      await page.route("**/api/v1/printers", (route) =>
        route.fulfill({ json: [aPrinter({ id: 7, name: "Workshop printer" })] }),
      );
      await page.route("**/api/v1/printers/7/prepare-print?*", (route) =>
        route.fulfill({
          json: {
            slots: greyInBox ? [loaded, greyLoaded] : [loaded],
            tools: [
              ["25272A", 46],
              ["888C90", 90],
              ["266990", 32],
              ["FFFFFF", 58],
            ].map(([color_hex, weight_g], tool_index) => ({
              requirement: { tool_index, weight_g, color_hex, material_type: "PETG" },
              match:
                tool_index === 0
                  ? { state: "matched", slot: loaded }
                  : tool_index === 1 && greyInBox
                    ? { state: "matched", slot: greyLoaded }
                    : { state: "unmapped", slot: null },
            })),
          },
        }),
      );
      const writes: string[] = [];
      page.on("request", (request) => {
        if (
          request.method() === "POST" &&
          /\/send$|\/queue$|\/spoolman\/spools/.test(request.url())
        ) {
          writes.push(request.url());
        }
      });
      await page.goto("/models/1");
      if (colorScheme === "light") await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await dialog.getByRole("button", { name: "Destination", exact: true }).click();
      const picker = page.getByRole("dialog", { name: "Destination", exact: true });
      const option = picker.getByRole("option", { name: /^Workshop printer/ });
      if ((await option.getAttribute("aria-selected")) !== "true") await option.click();
      await picker.getByRole("button", { name: "Done" }).click();
      const review = dialog.getByRole("region", { name: "Used by this plate" });
      await expect(review.getByText("1 loaded · 2 from stock · 1 still needed")).toBeVisible();
      await expect(
        review.getByText("#27 · Shelf 2", { exact: true }).filter({ visible: true }),
      ).toBeVisible();
      await expect(review.getByText("#42 · Shelf 3", { exact: true })).toBeVisible();
      await expect(review.getByText("Close shade", { exact: true })).toBeVisible();
      const group = review.getByText("2 of 3 spools have enough filament", { exact: true });
      await group.focus();
      await group.press("Enter");
      await expect(review.getByText("#31 · Shelf 1")).toBeVisible();
      await expect(review.getByText("Short by 30 g")).toBeVisible();
      expect(await review.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(
        true,
      );
      await group.locator("..").screenshot({ path: testInfo.outputPath("spool-options.png") });
      await group.press("Space");
      await expect(review.getByText("#31 · Shelf 1")).toBeHidden();
      await review.screenshot({ path: testInfo.outputPath("shelf-spools.png") });
      await expect(review.getByRole("img", { name: "#34769A" })).toBeVisible();
      if (colorScheme === "light") {
        greyInBox = true;
        await dialog.getByRole("button", { name: "Cancel" }).click();
        await page.getByRole("button", { name: "Prepare print", exact: true }).click();
        await dialog.getByRole("button", { name: "Destination", exact: true }).click();
        if ((await option.getAttribute("aria-selected")) !== "true") await option.click();
        await picker.getByRole("button", { name: "Done" }).click();
        await expect(review.getByText("2 loaded · 1 from stock · 1 still needed")).toBeVisible();
        await expect(review.getByText(/Box slot 2 · Grey · #27/)).toBeVisible();
        await expect(review.getByText("#27 · Shelf 2", { exact: true })).toHaveCount(0);
      }
      expect(writes).toEqual([]);
    });
  }

  test("Prepare print identifies the loaded spool for this plate", async ({ page }) => {
    const printer = aPrinter({ id: 7, name: "Workshop printer" });
    const slots = [0, 1, 2, 3].map((index) => ({
      key: String(index),
      label: `Box slot ${index + 1}`,
      state: index === 3 ? "empty" : "loaded",
      spool_id: index === 1 ? 4 : null,
      spool_name: index === 1 ? "Grey" : null,
      spool_filament_id: index === 1 ? 8 : null,
      material: index === 1 ? "PETG" : null,
      color_hex: index === 1 ? "#808080" : null,
      remaining_weight_g: index === 1 ? 150 : null,
    }));
    await page.route("**/api/v1/printers", (route) => route.fulfill({ json: [printer] }));
    await page.route("**/api/v1/printers/7/prepare-print?*", (route) =>
      route.fulfill({
        json: {
          slots,
          tools: [
            {
              requirement: {
                tool_index: 1,
                material_type: "PETG",
                color_hex: "#FF4949",
                weight_g: 93.72,
              },
              match: { state: "matched", slot: slots[1] },
            },
          ],
        },
      }),
    );
    await page.route("**/api/v1/spoolman", (route) =>
      route.fulfill({ json: { enabled: true, connected: true } }),
    );
    await page.route("**/api/v1/fleet/compatibility", (route) =>
      route.fulfill({ json: { file_id: 2, requirements: [], printers: [] } }),
    );
    await page.route("**/api/v1/printers/7/send", (route) =>
      route.fulfill({ status: 409, json: { detail: "printer_unreachable" } }),
    );
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await dialog.getByRole("button", { name: "Destination", exact: true }).click();
    const picker = page.getByRole("dialog", { name: "Destination", exact: true });
    const option = picker.getByRole("option", { name: /^Workshop printer/ });
    if ((await option.getAttribute("aria-selected")) !== "true") await option.click();
    await picker.getByRole("button", { name: "Done" }).click();
    const setup = dialog.getByRole("region", { name: "Loaded printer slots" });
    await expect(setup.getByText("Box slot 4")).toBeVisible();
    await expect(setup.getByText("Grey · #4 · PETG · 150g")).toBeVisible();
    const review = dialog.getByRole("region", { name: "Used by this plate" });
    await expect(review.getByText(/T1 · PETG · 93.72/)).toBeVisible();
    await expect(review.getByText(/Box slot 2 · Grey · #4/)).toBeVisible();
    await expect(review.getByText("Loaded color differs")).toBeVisible();
    const sent = page.waitForRequest(
      (request) => request.method() === "POST" && request.url().endsWith("/printers/7/send"),
    );
    await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
    expect((await sent).postDataJSON()).toMatchObject({
      start_print: false,
      spool_id: null,
      spool_plan: [{ tool_index: 1, spool_id: 4 }],
    });
  });

  test("Prepare print confirms a newly insufficient spool before sending", async ({ page }) => {
    const printer = aPrinter({ id: 7, name: "Workshop printer" });
    const slots = [0, 1, 2, 3].map((index) => ({
      key: String(index),
      label: `Box slot ${index + 1}`,
      state: index === 3 ? "empty" : "loaded",
      spool_id: index === 1 ? 4 : null,
      spool_name: index === 1 ? "Grey" : null,
      spool_filament_id: index === 1 ? 8 : null,
      material: index === 1 ? "PETG" : null,
      color_hex: index === 1 ? "#808080" : null,
      remaining_weight_g: index === 1 ? 150 : null,
    }));
    await page.route("**/api/v1/printers", (route) => route.fulfill({ json: [printer] }));
    let remaining = 150;
    await page.route("**/api/v1/printers/7/prepare-print?*", (route) => {
      const slot = { ...slots[1], remaining_weight_g: remaining };
      return route.fulfill({
        json: {
          slots: slots.map((entry, index) => (index === 1 ? slot : entry)),
          tools: [
            {
              requirement: {
                tool_index: 1,
                material_type: "PETG",
                color_hex: "#FF4949",
                weight_g: 63.72,
              },
              match: { state: "matched", slot },
            },
            {
              requirement: {
                tool_index: 2,
                material_type: "PETG",
                color_hex: "#808080",
                weight_g: 30,
              },
              match: { state: "matched", slot },
            },
          ],
        },
      });
    });
    await page.route("**/api/v1/spoolman", (route) =>
      route.fulfill({ json: { enabled: true, connected: true } }),
    );
    await page.route("**/api/v1/fleet/compatibility", (route) =>
      route.fulfill({ json: { file_id: 2, requirements: [], printers: [] } }),
    );
    let sends = 0;
    await page.route("**/api/v1/printers/7/send", (route) => {
      sends++;
      return route.fulfill({ status: 409, json: { detail: "printer_unreachable" } });
    });
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await dialog.getByRole("button", { name: "Destination", exact: true }).click();
    const picker = page.getByRole("dialog", { name: "Destination", exact: true });
    const option = picker.getByRole("option", { name: /^Workshop printer/ });
    if ((await option.getAttribute("aria-selected")) !== "true") await option.click();
    await picker.getByRole("button", { name: "Done" }).click();
    const setup = dialog.getByRole("region", { name: "Loaded printer slots" });
    await expect(setup.getByText("Box slot 4")).toBeVisible();
    await expect(setup.getByText("Grey · #4 · PETG · 150g")).toBeVisible();
    const review = dialog.getByRole("region", { name: "Used by this plate" });
    await expect(review.getByText(/T1, T2 · PETG · 93.72/)).toBeVisible();
    await expect(review.getByText(/Box slot 2 · Grey · #4/)).toBeVisible();
    await expect(review.getByText("Loaded color differs")).toBeVisible();
    remaining = 70;
    const send = dialog.getByRole("button", { name: "Send to printer", exact: true });
    const warning = page.getByRole("dialog", { name: "Not enough filament" });
    await send.click();
    await expect(warning.getByText(/Workshop printer.*Box slot 2.*Grey.*#4/)).toBeVisible();
    await expect(warning.getByText(/Need 93.72.*70.*23.72/)).toBeVisible();
    await warning.getByRole("button", { name: "Cancel" }).click();
    await expect(warning).toBeHidden();
    expect(sends).toBe(0);
    await send.click();
    await expect(warning).toBeVisible();
    remaining = 60;
    await warning.getByRole("button", { name: "Send anyway" }).click();
    await expect(warning.getByText(/Need 93.72.*60.*33.72/)).toBeVisible();
    expect(sends).toBe(0);
    const sent = page.waitForRequest(
      (request) => request.method() === "POST" && request.url().endsWith("/printers/7/send"),
    );
    await warning.getByRole("button", { name: "Send anyway" }).click();
    expect((await sent).postDataJSON()).toMatchObject({
      start_print: false,
      spool_id: null,
      spool_plan: [
        { tool_index: 1, spool_id: 4 },
        { tool_index: 2, spool_id: 4 },
      ],
    });
  });

  test("keeps the library return URL when opening the captured source", async ({ page }) => {
    const destination = "/?c=examples&scope=here&sort=name-asc&cid=12";
    await page.goto(`/models/1?${new URLSearchParams({ return: destination })}`);
    await selectModelDetailTab(page, "Source and license");
    expect(new URL(page.url()).searchParams.get("return")).toBe(destination);
    await expect(page.getByRole("link", { name: "Back", exact: true })).toHaveAttribute(
      "href",
      destination,
    );
    await expect(page.getByRole("region", { name: "Source information" })).toBeInViewport();
    await expect(page.getByRole("heading", { name: "Whole source geometry" })).toHaveCount(0);
  });

  test("explains the missing G-code from either entry point", async ({ page }) => {
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          files: [aRevision({ id: 9, original_filename: "project.3mf", file_type: "3mf" })],
        }),
      }),
    );
    await page.goto("/models/1");
    const summary = page.getByRole("region", { name: "Current revision" });
    await expect(summary.getByText("No G-code revision")).toBeInViewport();
    await summary.getByRole("button", { name: "Open in slicer" }).click();
    await expect(page.getByRole("menuitem", { name: "Download original file" })).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("tab", { name: /^Activity/ }).click();
    await expect(page.getByRole("button", { name: "Record result", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Add revision", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Add G-code revision" })).toBeVisible();
  });

  test("Source tab displays and replaces a private representative cover", async ({ page }) => {
    await page.goto("/models/1");
    await selectModelDetailTab(page, "Source and license");

    await expect(
      page.getByRole("heading", { name: "Source information", exact: true }),
    ).toBeVisible();
    await expect(page.getByTestId("source-identity-panel")).toBeVisible();
    await expect(page.getByRole("region", { name: "Captured fields" })).toBeVisible();
    await expect(page.getByRole("img", { name: /private representative cover/i })).toBeVisible();
    await page.getByRole("button", { name: "Edit source", exact: true }).click();
    await page.getByLabel("Replace cover").setInputFiles({
      name: "replacement.png",
      mimeType: "image/png",
      buffer: Buffer.from("replacement"),
    });
    const dialog = page.getByRole("dialog", { name: "Replace private cover?" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Replace cover" }).click();
    await expect(page.getByRole("img", { name: /private representative cover/i })).toBeVisible();
  });

  test("Source tab keeps metadata readable at the minimum details-panel width", async ({
    page,
  }) => {
    await page.addInitScript(() => {
      localStorage.setItem("ps-model-detail-inspector-preferred-width", "400");
    });
    await page.goto("/models/1");
    await selectModelDetailTab(page, "Source and license");

    const sidebar = page.getByTestId("model-detail-sidebar");
    const identity = sidebar.getByRole("region", { name: "Source information", exact: true });
    const sourceUrl = identity.getByRole("link", { name: /^Printables · Fixture maker/ });
    const description = page.getByText(
      "New balloon-powered speedboat with an inflation adapter and twin nozzles for straight, long-lasting fun.",
      { exact: true },
    );
    const creator = sidebar.getByRole("definition").filter({ hasText: /^Fixture maker$/ });

    await expect(sidebar).toBeVisible();
    await expect(description).toBeVisible();
    const [sidebarBox, identityBox, sourceUrlBox, descriptionBox, creatorBox] = await Promise.all([
      sidebar.boundingBox(),
      identity.boundingBox(),
      sourceUrl.boundingBox(),
      description.boundingBox(),
      creator.boundingBox(),
    ]);

    expect(sidebarBox?.width).toBeCloseTo(400, 0);
    expect(sourceUrlBox!.y).toBeGreaterThan(identityBox!.y);
    expect(sourceUrlBox!.x + sourceUrlBox!.width).toBeLessThanOrEqual(
      sidebarBox!.x + sidebarBox!.width,
    );
    expect(descriptionBox!.width).toBeGreaterThan(200);
    expect(creatorBox!.y).toBeGreaterThan(descriptionBox!.y + descriptionBox!.height);
  });

  test("anchors print history dialogs to their originating controls", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/models/1");
    await selectModelDetailTab(page, /Activity/);
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");

    const viewport = page.viewportSize()!;
    for (const [action, title] of [
      ["Record result", "Record result"],
      ["Import from printer", "Import from printer"],
    ]) {
      const opener = page.getByRole("button", { name: action, exact: true });
      await opener.click();
      const dialog = page.getByRole("dialog", { name: title });
      await expect(dialog).toBeVisible();
      const box = (await dialog.boundingBox())!;
      expect(box.x + box.width / 2).toBeCloseTo(viewport.width / 2, 0);
      expect(box.y + box.height / 2).toBeCloseTo(viewport.height / 2, 0);
      await expect(dialog.getByRole("button", { name: "Cancel" })).toBeInViewport();
      await page.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
      await expect(opener).toBeFocused();
    }
  });

  test("fits all essential result controls in the record dialog", async ({ page }) => {
    await page.goto("/models/1?tab=history");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("button", { name: "Record result", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Record result" });
    const revision = dialog.getByRole("button", { name: "G-code Revision", exact: true });
    const printer = dialog.getByRole("button", { name: "Printer", exact: true });
    const outcome = dialog.getByRole("group", { name: "Observed outcome" });
    await expect(revision).toBeVisible();
    await expect(outcome).toBeVisible();
    const left = (await revision.boundingBox())!;
    const right = (await printer.boundingBox())!;
    expect(right.y).toBeCloseTo(left.y, 0);
    expect(left.x + left.width).toBeLessThanOrEqual(right.x + 1);

    await printer.click();
    await page.getByRole("button", { name: "Other (not listed)…", exact: true }).click();
    await dialog.getByRole("textbox", { name: "Printer name" }).fill("Workshop printer");
    await outcome.getByRole("radio", { name: "Failed", exact: true }).check();
    await dialog.getByRole("textbox", { name: "What went wrong" }).fill("Lifted corner");
    const save = dialog.getByRole("button", { name: "Save record", exact: true });
    await expect(save).toBeEnabled();
    await expect(save).toBeInViewport();
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("contains long choice lists inside the record dialog", async ({ page }) => {
    await page.route("**/api/v1/printers", (route) =>
      route.fulfill({
        json: Array.from({ length: 12 }, (_, index) =>
          aPrinter({ id: index + 1, name: `Workshop printer ${index + 1}` }),
        ),
      }),
    );
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          files: Array.from({ length: 24 }, (_, index) =>
            aRevision({
              id: index + 1,
              gcode_revision_number: index + 1,
              original_filename: `housing-plate-${index + 1}.gcode`,
            }),
          ),
        }),
      }),
    );
    await page.goto("/models/1?tab=history");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("button", { name: "Record result", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Record result" });
    const initialHeight = await dialog.evaluate((element) => getComputedStyle(element).height);

    for (const [field, count, term, match, label] of [
      ["Printer", 12, "printer 12", "Workshop printer 12", "Workshop printer 12"],
      ["G-code Revision", 24, "housing-plate-24", "Rev 24 housing-plate-24.gcode", "Rev 24"],
    ] as const) {
      const trigger = dialog.getByRole("button", { name: field, exact: true });
      await trigger.click();
      const picker = page.getByRole("dialog", { name: field, exact: true });
      const list = picker.getByRole("listbox", { name: field });
      await expect(list.getByRole("option")).toHaveCount(count);
      expect(await list.evaluate((node) => node.scrollHeight > node.clientHeight)).toBe(true);
      await expect(dialog).toHaveCSS("height", initialHeight);

      const search = picker.getByRole("combobox", { name: "Search" });
      await expect(search).toBeFocused();
      await search.fill(term);
      await expect(list.getByRole("option", { name: match, exact: true })).toHaveCount(1);
      await search.press("ArrowDown");
      await search.press("Enter");
      await expect(trigger).toContainText(label);
      await expect(trigger).toBeFocused();
    }

    const printer = dialog.getByRole("button", { name: "Printer", exact: true });
    await printer.click();
    const picker = page.getByRole("dialog", { name: "Printer", exact: true });
    await picker.getByRole("combobox", { name: "Search" }).fill("unknown printer");
    await expect(picker.getByRole("status")).toHaveText("No matching options.");
    await picker.getByRole("button", { name: "Other (not listed)…", exact: true }).click();
    await expect(dialog.getByRole("textbox", { name: "Printer name" })).toBeVisible();
  });

  test("print history explains exact, partial, and basic evidence with safe download", async ({
    page,
  }) => {
    await page.goto("/models/1");
    await selectModelDetailTab(page, /Activity/);

    const evidence = page.getByTestId("print-job-reproducibility");
    await expect(evidence).toHaveCount(3);
    await expect(
      evidence.getByTestId("reproducibility-level").filter({ hasText: "Exactly reproducible" }),
    ).toHaveCount(1);
    const exactBadge = evidence
      .getByTestId("reproducibility-level")
      .filter({ hasText: "Exactly reproducible" });
    await expect(exactBadge).toHaveCSS("text-transform", "none");
    await expect(exactBadge).toHaveCSS("border-top-width", "1px");
    await expect(
      evidence.getByTestId("reproducibility-level").filter({ hasText: "Partially reproducible" }),
    ).toHaveCount(1);
    await expect(
      evidence.getByTestId("reproducibility-level").filter({ hasText: "External/basic evidence" }),
    ).toHaveCount(1);
    await expect(page.getByText(/Error code: bambu_ftps_unavailable/)).toBeVisible();
    await expect(
      page.getByText("The printer cache is unavailable.", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Bambu project label", { exact: true })).toBeVisible();
    await expect(evidence.nth(0).getByText("Archived artifact", { exact: true })).toHaveCount(1);
    await expect(evidence.getByRole("button", { name: /download archived artifact/i })).toHaveCount(
      1,
    );
    await expect(evidence.nth(0).getByRole("button", { name: /preview toolpath/i })).toHaveCount(1);
    await expect(evidence.getByRole("link", { name: "Open model detail" })).toHaveCount(1);

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      evidence.getByRole("button", { name: /download archived artifact/i }).click(),
    ]);
    expect(download.suggestedFilename()).toBe("benchy.gcode");

    const [toolpathRequest] = await Promise.all([
      page.waitForRequest((request) => request.url().endsWith("/api/v1/files/2/toolpath-preview")),
      evidence
        .nth(0)
        .getByRole("button", { name: /preview toolpath/i })
        .click(),
    ]);
    expect(toolpathRequest.method()).toBe("GET");
    const toolpathDialog = page.getByRole("dialog", { name: "Toolpath preview" });
    await expect(toolpathDialog).toBeVisible();
    await expect(toolpathDialog.getByRole("slider", { name: "Current layer" })).toHaveAttribute(
      "aria-valuetext",
      "Layer 1 / 1",
    );
    await page.keyboard.press("Escape");
    await expect(toolpathDialog).toHaveCount(0);
  });

  test("model detail uses focused send dialog and compact actions", async ({ page }) => {
    await page.goto("/models/1");

    await page.getByRole("heading", { level: 1 }).click({ button: "right" });
    await expect(page.getByRole("menuitem", { name: "Share", exact: true })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "Delete model" })).toBeVisible();
    await page.keyboard.press("Escape");

    await page.getByRole("tab", { name: /^Print/ }).click();
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await expect(dialog).toBeVisible();
    const destination = dialog.getByRole("button", { name: "Destination", exact: true });
    await destination.click();
    const picker = page.getByRole("dialog", { name: "Destination", exact: true });
    await picker.getByRole("option", { name: /^ender\b/i }).click();
    await picker.getByRole("button", { name: "Done", exact: true }).click();
    await expect(destination).toContainText("ender");
    await expect(dialog.getByRole("button", { name: "Revision", exact: true })).toBeVisible();
    await expect(dialog.getByRole("checkbox", { name: "Start print immediately" })).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Send to printer" })).toBeEnabled();
    const scrollRegion = dialog.getByTestId("send-dialog-scroll-region");
    const [scrollBox, revisionBox] = await Promise.all([
      scrollRegion.boundingBox(),
      dialog.getByRole("button", { name: "Revision", exact: true }).boundingBox(),
    ]);
    expect(scrollBox).not.toBeNull();
    expect(revisionBox).not.toBeNull();
    expect(revisionBox!.x - scrollBox!.x).toBeGreaterThanOrEqual(2);
  });

  test("saves a revision failure note with Control Enter", async ({ page }) => {
    await page.goto("/models/1");
    await page.getByRole("tab", { name: /^Print/ }).click();
    await page
      .getByRole("list", { name: "Revisions", exact: true })
      .getByRole("button", { name: /^Rev 1\b/ })
      .press("2");
    const dialog = page.getByRole("dialog", { name: "Record result", exact: true });
    await expect(dialog.getByRole("radio", { name: "Failed", exact: true })).toBeChecked();
    await dialog.getByRole("button", { name: "Printer", exact: true }).click();
    await page.getByRole("option", { name: "ender", exact: true }).click();
    await dialog.getByRole("textbox", { name: "What went wrong" }).fill("Corner lifted");
    const saved = page.waitForRequest(
      (request) => request.method() === "POST" && request.url().endsWith("/models/1/print-jobs"),
    );
    await page.keyboard.press("Control+Enter");
    expect((await saved).postDataJSON()).toMatchObject({
      file_id: 2,
      printer_id: 3,
      state: "failed",
      error: "Corner lifted",
    });
    await expect(dialog).toHaveCount(0);
  });

  test("opens the revision cost estimate from Print", async ({ page }) => {
    await page.goto("/models/1");
    await selectModelDetailTab(page, "Cost estimate");

    await expect(page.getByRole("tabpanel", { name: "Cost estimate" })).toBeVisible();
  });

  test("keeps an inspected revision independent of its recommendation", async ({ page }) => {
    const first = aRevision({
      id: 11,
      version: 1,
      gcode_revision_number: 1,
      is_recommended: true,
      original_filename: "recommended.gcode",
      metadata: aMetadata({ material_type: "PLA", printer_model: "Prusa MK4" }),
    });
    const second = aRevision({
      id: 12,
      version: 2,
      gcode_revision_number: 2,
      original_filename: "inspected.gcode",
      metadata: aMetadata({ material_type: "PETG", printer_model: "Prusa MK4" }),
    });
    let writes = 0;
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({ json: aModel({ files: [first, second] }) }),
    );
    page.on("request", (request) => {
      if (
        ["PATCH", "PUT", "POST"].includes(request.method()) &&
        /\/files\/(11|12)/.test(request.url())
      )
        writes++;
    });
    await page.goto("/models/1");
    await selectModelDetailTab(page, "Print settings");
    const settings = page.getByRole("tabpanel", { name: "Print settings" });
    const previous = settings.getByRole("button", { name: /^Rev 1\b/ });
    await expect(previous).toHaveCSS("border-top-color", "rgba(0, 0, 0, 0)");
    await previous.click();
    const picker = page.getByRole("menu", { name: "Inspect revision" });
    await expect(picker.getByRole("menuitemradio", { name: /^Rev 1\b/ })).toBeChecked();
    await picker.getByRole("menuitemradio", { name: /^Rev 2\b/ }).click();
    await expect(settings.getByRole("button", { name: /^Rev 2\b/ })).toBeVisible();
    await expect(
      page.getByTestId("model-detail-sidebar").getByText("PETG", { exact: true }),
    ).toBeVisible();
    await selectModelDetailTab(page, "Print settings");
    await expect(
      page.getByTestId("model-detail-sidebar").getByText("PETG", { exact: true }),
    ).toBeVisible();
    await page.getByRole("tab", { name: /^Print/ }).click();
    await page.getByRole("button", { name: "Prepare print", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Revision", exact: true })).toContainText(
      /Rev 2/,
    );
    await page.keyboard.press("Escape");
    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    const recommended = page.getByRole("button", { name: /^Rev \d+\b/ });
    await recommended.press("Enter");
    await expect(page.getByRole("tabpanel", { name: "Print" })).toBeFocused();
    await selectModelDetailTab(page, "Print settings");
    await expect(previous).toBeVisible();
    expect(writes).toBe(0);
  });

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1908, height: 905 },
    { width: 390, height: 844 },
  ]) {
    test(`keeps the model preview mounted across tabs at ${viewport.width}×${viewport.height}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.goto("/models/1");
      const preview = page.getByRole("region", { name: "Preview", exact: true });
      const original = await preview.elementHandle();
      const about = page.getByRole("region", { name: "Model details" });
      await expect(about).toBeVisible();
      await selectModelDetailTab(page, "Print settings");
      await expect(about).toBeHidden();
      expect(await original!.evaluate((node) => node.isConnected)).toBe(true);
      await page.getByRole("tab", { name: "Overview", exact: true }).click();
      const tabs = (await page.getByRole("tablist").boundingBox())!;
      const viewer = (await preview.boundingBox())!;
      const inspector = (await page.getByTestId("model-detail-sidebar").boundingBox())!;
      expect(tabs.x).toBeGreaterThanOrEqual(inspector.x);
      expect(tabs.x + tabs.width).toBeLessThanOrEqual(inspector.x + inspector.width);
      if (viewport.width > 767) {
        expect(viewer.x + viewer.width).toBeLessThanOrEqual(inspector.x);
        expect(inspector.y + inspector.height).toBeLessThanOrEqual(viewport.height);
      }
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
    });
  }

  test("keeps canvas size while inspecting model geometry", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/models/1");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    const sidebar = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    if ((await sidebar.getAttribute("aria-expanded")) === "false") await sidebar.click();
    const overview = page.getByRole("tab", { name: "Overview", exact: true });
    const files = page.getByRole("tab", { name: /^Files/ });
    await expect(page.getByRole("heading", { name: "Model details" })).toBeVisible();
    const original = await preview.elementHandle();
    const initialHeight = (await preview.boundingBox())!.height;
    await overview.press("ArrowRight");
    await expect(files).toBeFocused();
    const sources = page.getByRole("tabpanel", { name: "Files", exact: true });
    await expect(sources.getByText("SHA-256", { exact: true })).toBeVisible();
    await expect.poll(async () => (await preview.boundingBox())!.height).toBeCloseTo(initialHeight);
    await overview.click();
    await expect(page.getByRole("heading", { name: "Model details" })).toBeVisible();
    await expect.poll(async () => (await preview.boundingBox())!.height).toBeCloseTo(initialHeight);
    expect(await original!.evaluate((node) => node.isConnected)).toBe(true);
  });

  test("keeps the default inspector width when the desktop workspace resizes", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/models/1");
    await collapseNavigationSidebar(page);
    const inspector = page.getByTestId("model-detail-sidebar");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    await expect(inspector).toHaveCSS("width", "490px");
    const widePreview = (await preview.boundingBox())!.width;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await expect(inspector).toHaveCSS("width", "490px");
    await expect.poll(async () => (await preview.boundingBox())!.width).toBeLessThan(widePreview);
    expect(
      await page.evaluate(() => localStorage.getItem("ps-model-detail-inspector-preferred-width")),
    ).toBeNull();
  });

  test("model detail tabs fit and details sidebar width persists", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/models/1");

    const sidebar = page.getByTestId("model-detail-sidebar");
    const tablist = page.getByRole("tablist");
    const lastTab = tablist.getByRole("tab", { name: /Activity/ });
    const [tablistBox, lastTabBox] = await Promise.all([
      tablist.boundingBox(),
      lastTab.boundingBox(),
    ]);
    expect(tablistBox).not.toBeNull();
    expect(lastTabBox).not.toBeNull();
    expect(lastTabBox!.x + lastTabBox!.width).toBeLessThanOrEqual(
      tablistBox!.x + tablistBox!.width + 1,
    );

    const initialWidth = (await sidebar.boundingBox())!.width;
    const resizeHandle = page.getByRole("separator", { name: "Resize details panel" });
    const handleBox = await resizeHandle.boundingBox();
    expect(handleBox).not.toBeNull();
    await page.mouse.move(handleBox!.x + handleBox!.width / 2, handleBox!.y + 100);
    await page.mouse.down();
    await page.mouse.move(handleBox!.x - 120, handleBox!.y + 100, { steps: 5 });
    await page.mouse.up();

    await expect
      .poll(async () => (await sidebar.boundingBox())!.width)
      .toBeGreaterThan(initialWidth + 100);
    const resizedWidth = (await sidebar.boundingBox())!.width;
    await page.reload();
    await expect
      .poll(async () => (await sidebar.boundingBox())!.width)
      .toBeCloseTo(resizedWidth, 0);
  });

  test("keeps Model detail navigation on one row at 1280 pixels", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/models/1");
    const inspector = page.getByTestId("model-detail-sidebar");
    const navigation = inspector.locator(".model-detail-tabs");
    await expect(navigation.getByRole("tab")).toHaveText([
      "Overview",
      /^Files\b/,
      "Documentation",
      /^Print\b/,
      /^Activity\b/,
    ]);
    expect(
      await navigation.evaluate((element) => element.scrollWidth === element.clientWidth),
    ).toBe(true);

    const activity = navigation.getByRole("tab", { name: /^Activity/ });
    await activity.click();
    await expect(inspector.getByRole("tabpanel", { name: "Activity" })).toBeVisible();
    await expect(activity).toHaveAttribute("aria-selected", "true");
  });

  test("keeps the recommendation visible in a short Overview window", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.route("**/api/v1/models/1", (route) =>
      route.fulfill({
        json: aModel({
          files: [aRevision({ id: 11, is_recommended: true, gcode_revision_number: 1 })],
        }),
      }),
    );
    await page.goto("/models/1");
    const overview = page.getByRole("tabpanel", { name: "Overview" });
    await expect(overview.getByRole("button", { name: /^Rev \d+\b/ })).toBeInViewport({
      ratio: 0.95,
    });
    await expect(overview.getByRole("button", { name: "Add to queue", exact: true })).toHaveCount(
      0,
    );
  });

  test("add revision modal uses designed file picker and labeled fields", async ({ page }) => {
    await page.goto("/models/1");
    await page.getByRole("tab", { name: /Print/ }).click();
    await page.getByRole("button", { name: "Add revision", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Add G-code revision" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Choose file", exact: true })).toBeVisible();
    await expect(dialog.getByLabel(/Revision label/)).toBeVisible();
    await expect(dialog.getByLabel(/Notes/)).toBeVisible();
    await expect(
      dialog.getByRole("radio", { name: "Make this Revision recommended" }),
    ).toBeVisible();
    const add = dialog.getByRole("button", { name: "Add revision", exact: true });
    await add.click();
    await expect(dialog.getByRole("alert")).toHaveText("Choose a G-code file first.");

    await dialog.locator(`input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]`).setInputFiles({
      name: "stronger-walls.gcode",
      mimeType: "text/plain",
      buffer: Buffer.from("; generated by OrcaSlicer\nG28\n"),
    });
    await expect(dialog.getByText("stronger-walls.gcode")).toBeVisible();
    await expect(dialog.getByRole("alert")).toHaveCount(0);
    await expect(add).toBeEnabled();
  });
});
