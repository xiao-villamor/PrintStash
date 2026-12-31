/** Standalone similarity retains the independently printable Models after human review. */
import { selectModelDetailTab } from "../model-detail-navigation";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, modelCard, openFilters } from "./util";
import type { Page } from "@playwright/test";

const API = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}`;

function similarCandidatesFilter(page: Page) {
  return page
    .getByRole("group", { name: "Has similar candidates", exact: true })
    .getByRole("button", { name: "Yes", exact: true });
}

test.use({ trace: "retain-on-failure" });

test.afterEach(async ({ page }) => {
  await page.request.patch(`${API}/api/v1/similarity/settings`, { data: { enabled: false } });
});

/** Translate a copy of the repository's binary STL; preserve its normals. */
function calibrationCube(offset: number) {
  const bytes = readFileSync(new URL("../../../testdata/Calibration Cube.stl", import.meta.url));
  const faces = bytes.readUInt32LE(80);
  for (let face = 0; face < faces; face++)
    for (let vertex = 0; vertex < 3; vertex++) {
      const at = 84 + face * 50 + 12 + vertex * 12;
      bytes.writeFloatLE(bytes.readFloatLE(at) + offset, at);
    }
  return bytes;
}

test.describe("Standalone similarity", () => {
  test("keeps a pointer selection when lazy filter values arrive", async ({ page }, testInfo) => {
    const collection = await page.request.post("/api/v1/collections", {
      data: { name: `Filter check ${Date.now()}` },
    });
    expect(collection.status()).toBe(201);
    const { id } = await collection.json();
    let release = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/v1/models/facets**", async (route) => {
      await pending;
      await route.continue();
    });
    try {
      await page.goto("/?type=all&sort=date-desc");
      await expect(page.getByRole("heading", { name: "Models", exact: true })).toBeVisible();
      await expect(page.getByRole("complementary").locator(".animate-pulse")).toHaveCount(0);
      await collapseNavigationSidebar(page);
      await openFilters(page);
      const filters = page.getByRole("dialog", { name: "Filter Models", exact: true });
      const loading = filters.getByRole("status").filter({ hasText: "Loading filter values…" });
      await expect(loading).toBeVisible();
      const filter = similarCandidatesFilter(page);
      await filter.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await filters.screenshot({ path: testInfo.outputPath("filters-loading.png") });
      const box = await filter.boundingBox();
      expect(box).not.toBeNull();
      await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2);
      await page.mouse.down();
      const response = page.waitForResponse((value) =>
        new URL(value.url()).pathname.endsWith("/api/v1/models/facets"),
      );
      release();
      expect((await response).ok()).toBe(true);
      await expect(loading).toHaveCount(0);
      expect(await filter.boundingBox()).toEqual(box);
      await page.mouse.up();

      await expect(filter).toHaveAttribute("aria-pressed", "true");
      await expect(page).toHaveURL(/has_similar_candidates=yes/);
      await filters.screenshot({ path: testInfo.outputPath("filters-selected.png") });
      await page.reload();
      await openFilters(page);
      await expect(filter).toHaveAttribute("aria-pressed", "true");
    } finally {
      release();
      await page.request.delete(`/api/v1/collections/${id}`);
    }
  });
  test("keeps a draft budget while a real analysis refreshes settings", async ({ page }) => {
    const enabled = await page.request.patch(`${API}/api/v1/similarity/settings`, {
      data: { enabled: true, embeddings_enabled: false, triangle_cap: 180000 },
    });
    expect(enabled.ok()).toBe(true);
    await page.goto("/library/similar");
    await page.getByRole("tab", { name: "Analysis settings", exact: true }).click();
    const form = page.getByRole("form", { name: "Similar models" });
    const budget = form.getByRole("spinbutton", { name: "Triangle limit per mesh" });
    await budget.fill("150000");
    const remote = await page.request.patch(`${API}/api/v1/similarity/settings`, {
      data: { triangle_cap: 190000 },
    });
    expect(remote.ok()).toBe(true);
    await page.getByRole("tab", { name: "Matches", exact: true }).click();
    const [runResponse, statusResponse] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/similarity/runs") &&
          response.request().method() === "POST",
      ),
      page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/similarity/status") &&
          response.request().method() === "GET",
      ),
      page.getByRole("button", { name: "Start analysis", exact: true }).click(),
    ]);
    expect(runResponse.ok()).toBe(true);
    const run = await runResponse.json();
    expect((await statusResponse.json()).settings.triangle_cap).toBe(190000);
    await page.getByRole("tab", { name: "Analysis settings", exact: true }).click();
    await expect(budget).toHaveValue("150000");
    await form.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("Similarity settings saved")).toBeVisible();
    const saved = await page.request.get(`${API}/api/v1/similarity/status`);
    expect((await saved.json()).settings.triangle_cap).toBe(150000);
    await page.request.post(`${API}/api/v1/similarity/runs/${run.id}/cancel`);
  });
  test("@critical reviews similar Models without grouping or changing Artifacts", async ({
    page,
  }, testInfo) => {
    test.setTimeout(420_000);
    const prefix = `similarity-${Date.now()}`;
    await page.goto("/library/similar");
    // Development tooling is outside the preview; its floating button can obscure
    // just one canvas when Playwright scrolls it into view for a pixel comparison.
    await page.addStyleTag({
      content:
        '[aria-label="Open Tanstack query devtools"], [title="Open Tanstack query devtools"] { display: none !important; }',
    });
    await page.getByRole("tab", { name: "Analysis settings", exact: true }).click();
    const settings = page.getByRole("form", { name: "Similar models" });
    const enabled = settings.getByRole("switch", { name: "Enable similarity analysis" });
    if (!(await enabled.isChecked())) await enabled.click();
    await settings.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("Similarity settings saved")).toBeVisible();
    for (const [label, width, height] of [
      ["desktop", 1920, 1080],
      ["mobile", 390, 844],
    ] as const) {
      await page.setViewportSize({ width, height });
      await settings
        .locator("..")
        .screenshot({ path: testInfo.outputPath(`settings-${label}.png`) });
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
    }
    await page.setViewportSize({ width: 1920, height: 1080 });
    const models: { id: number; name: string; hashes: string[] }[] = [];
    try {
      for (let index = 0; index < 2; index++) {
        const name = `${prefix}-${index}`;
        const mesh = calibrationCube(index * 40);
        // A distinct STL header avoids content deduplication across failed attempts.
        Buffer.from(name).copy(mesh, 0, 0, 80);
        const revision = Buffer.concat([
          readFileSync(
            new URL("../../../testdata/Calibration Cube_PLA_19m6s.gcode", import.meta.url),
          ),
          Buffer.from(`\n; Similarity fixture: ${name}\n`),
        ]);
        await page.goto("/");
        await page.getByRole("button", { name: "Upload", exact: true }).click();
        const dialog = page.getByRole("dialog", { name: "Upload model" });
        await dialog
          .locator(
            'input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]',
          )
          .setInputFiles({ name: `${name}.stl`, mimeType: "model/stl", buffer: mesh });
        await dialog
          .locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]')
          .setInputFiles({ name: `${name}.gcode`, mimeType: "text/plain", buffer: revision });
        await page.getByRole("textbox", { name: "Model name", exact: true }).fill(name);
        await page.getByRole("button", { name: /upload to library/i }).click();
        await expect(dialog).toHaveCount(0);
        await page.getByRole("button", { name: "Notifications" }).click();
        const task = page.getByText(`Upload ${name}`, { exact: true }).locator("..");
        await expect(task.getByText("completed", { exact: true })).toBeVisible({ timeout: 60_000 });
        await page.getByRole("button", { name: "Notifications" }).click();
        await page.goto("/");
        const card = modelCard(page, name);
        await expect(card).toBeVisible({ timeout: 60_000 });
        const href = await card.getAttribute("href");
        models.push({
          id: Number(new URL(href!, page.url()).pathname.split("/").at(-1)),
          name,
          hashes: [mesh, revision]
            .map((bytes) => createHash("sha256").update(bytes).digest("hex"))
            .sort(),
        });
      }
      await page.goto(`/models/${models[0].id}`);
      await selectModelDetailTab(page, "Similar");
      const [findResponse] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.url().endsWith(`/models/${models[0].id}/similar/query`) &&
            response.request().method() === "POST",
        ),
        page.getByRole("button", { name: "Find similar", exact: true }).click(),
      ]);
      expect(findResponse.ok(), await findResponse.text()).toBe(true);
      expect((await findResponse.json()).run.id).toBeGreaterThan(0);
      const pair = page.getByRole("listitem").filter({ hasText: models[1].name });
      await expect(pair.getByRole("link", { name: "Compare" })).toBeVisible({ timeout: 60_000 });
      await test.step("Similarity Saved View survives navigation", async () => {
        const viewName = `Review similar ${Date.now()}`;
        await page.goto("/");
        await expect(modelCard(page, models[0].name)).toBeVisible();
        await expect(page.getByRole("complementary").locator(".animate-pulse")).toHaveCount(0);
        await openFilters(page);
        await similarCandidatesFilter(page).click();
        await expect(page).toHaveURL(/has_similar_candidates=yes/);
        await page.keyboard.press("Escape");
        const openViews = async () => {
          const pane = page.getByRole("complementary", { name: "Saved views", exact: true });
          if (!(await pane.isVisible()))
            await page
              .getByRole("navigation", { name: "Navigation", exact: true })
              .getByRole("button", { name: "Saved views", exact: true })
              .click();
          await pane.getByRole("button", { name: "Manage saved views" }).click();
          return page.getByRole("dialog", { name: "Saved views", exact: true });
        };
        await (await openViews()).getByRole("button", { name: "Save current view" }).click();
        await page.getByRole("textbox", { name: "View name", exact: true }).fill(viewName);
        const [savedView] = await Promise.all([
          page.waitForResponse(
            (response) =>
              response.url().endsWith("/api/v1/saved-views") &&
              response.request().method() === "POST",
          ),
          page.getByRole("button", { name: "Save view", exact: true }).click(),
        ]);
        expect(savedView.ok(), await savedView.text()).toBe(true);
        expect((await savedView.json()).name).toBe(viewName);
        await page.goto("/");
        await (await openViews()).getByRole("button", { name: viewName, exact: true }).click();
        await expect(page).toHaveURL(/has_similar_candidates=yes/);
        for (const model of models) await expect(modelCard(page, model.name)).toBeVisible();
      });
      await page.goto("/library/similar");
      await expect(page.getByRole("heading", { name: "Similar models", level: 1 })).toBeVisible({
        timeout: 60_000,
      });
      const compare = page
        .getByRole("listitem")
        .filter({ hasText: models[0].name })
        .filter({ hasText: models[1].name })
        .getByRole("link", { name: "Compare" });
      await expect(compare).toBeVisible({ timeout: 60_000 });
      await test.step("Review filters change the visible candidate set", async () => {
        await page.getByRole("button", { name: /^Filters/ }).click();
        await expect(page.getByRole("combobox", { name: "Collection", exact: true })).toBeVisible();
        await page.getByRole("tab", { name: "Confirmed", exact: true }).click();
        await expect(compare).toHaveCount(0);
        await page.getByRole("tab", { name: "To review", exact: true }).click();
        await expect(compare).toBeVisible();
        for (const [name, absent, reset] of [
          ["All evidence classes", "repaired", ""],
          ["Current evidence", "stale", "current"],
          ["All formats", "3mf", ""],
          ["All sources", "external", ""],
        ]) {
          const filter = page.getByRole("combobox", { name, exact: true });
          await filter.selectOption(absent);
          await expect(compare).toHaveCount(0);
          await filter.selectOption(reset);
          await expect(compare).toBeVisible();
        }
        const knownGood = page.getByRole("checkbox", { name: "Has a known-good Revision" });
        await knownGood.click();
        await expect(compare).toHaveCount(0);
        await knownGood.click();
        await expect(compare).toBeVisible();
        await page.getByRole("button", { name: /^Filters/ }).click();
      });
      for (const [label, width, height] of [
        ["desktop", 1920, 1080],
        ["mobile", 390, 844],
      ] as const) {
        await page.setViewportSize({ width, height });
        await page.screenshot({ path: testInfo.outputPath(`queue-${label}.png`), fullPage: true });
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
        ).toBe(true);
      }
      await page.setViewportSize({ width: 1920, height: 1080 });
      await compare.click();
      await expect(
        page.getByRole("heading", { name: "Compare models", exact: true }),
      ).toBeVisible();
      await expect(page.getByText("Identical geometry", { exact: true })).toBeVisible();
      await expect(
        page.getByRole("table", { name: "Measurements and print history", exact: true }),
      ).toBeInViewport({ ratio: 1 });
      for (const label of [
        "Sampled Chamfer distance",
        "Sampled Hausdorff distance",
        "Voxel overlap",
        "Independent surface samples",
      ]) {
        await expect(page.getByText(label, { exact: true })).toBeInViewport({ ratio: 1 });
      }
      for (const name of ["Confirm match", "Reject match", "Review later"]) {
        await expect(page.getByRole("button", { name, exact: true })).toBeInViewport({ ratio: 1 });
      }
      await expect(page.locator("canvas")).toHaveCount(2);
      const left = page.locator("canvas").nth(0);
      const originalView = await left.screenshot({
        style:
          '[aria-label="Open Tanstack query devtools"], [title="Open Tanstack query devtools"] { display: none !important; }',
      });
      const canvasBounds = (await left.boundingBox())!;
      await page.mouse.move(
        canvasBounds.x + canvasBounds.width / 2,
        canvasBounds.y + canvasBounds.height / 2,
      );
      await page.mouse.down();
      await page.mouse.move(
        canvasBounds.x + canvasBounds.width / 2 + 80,
        canvasBounds.y + canvasBounds.height / 2 + 35,
        { steps: 8 },
      );
      await page.mouse.up();
      await expect
        .poll(async () =>
          (
            await left.screenshot({
              style:
                '[aria-label="Open Tanstack query devtools"], [title="Open Tanstack query devtools"] { display: none !important; }',
            })
          ).equals(originalView),
        )
        .toBe(false);
      await page.getByRole("button", { name: "Overlay meshes", exact: true }).click();
      await expect(page.locator("canvas")).toHaveCount(1);
      await expect(
        page.getByRole("button", { name: "Overlay meshes", exact: true }),
      ).toHaveAttribute("aria-pressed", "true");
      await page.getByRole("button", { name: "Side by side", exact: true }).click();
      await expect(page.locator("canvas")).toHaveCount(2);
      await expect(page.getByRole("button", { name: /Family/ })).toHaveCount(0);
      await page.screenshot({
        path: testInfo.outputPath("similarity-desktop.png"),
        fullPage: true,
      });
      await page.setViewportSize({ width: 390, height: 844 });
      await expect(page.getByRole("button", { name: "Confirm match" })).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
      await page.screenshot({ path: testInfo.outputPath("similarity-mobile.png"), fullPage: true });
      let confirmed = false;
      for (let attempt = 0; attempt < 3; attempt++) {
        await page.getByRole("button", { name: "Confirm match" }).click();
        const [reviewResponse] = await Promise.all([
          page.waitForResponse(
            (response) =>
              response.url().endsWith("/decision") && response.request().method() === "POST",
          ),
          page.getByRole("dialog").getByRole("button", { name: "Confirm match" }).click(),
        ]);
        if (reviewResponse.ok()) {
          confirmed = true;
          break;
        }
        expect(reviewResponse.status(), await reviewResponse.text()).toBe(409);
        await expect(page.getByRole("alert")).toContainText("This evidence changed");
        await page.reload();
        await expect(page.getByRole("heading", { name: "Compare models" })).toBeVisible();
      }
      expect(confirmed).toBe(true);
      await expect(page.getByText("Resolution: evidence confirmed")).toBeVisible();
      await page.reload();
      await expect(page.getByText("Resolution: evidence confirmed")).toBeVisible();
      for (const model of models) {
        const response = await page.request.get(`${API}/api/v1/models/${model.id}`);
        expect(response.ok()).toBe(true);
        const body = await response.json();
        expect(body.name).toBe(model.name);
        expect(body.files.map((file: { sha256: string }) => file.sha256).sort()).toEqual(
          model.hashes,
        );
        expect(body.files.map((file: { file_type: string }) => file.file_type).sort()).toEqual([
          "gcode",
          "stl",
        ]);
      }
    } finally {
      for (const model of models) await page.request.delete(`${API}/api/v1/models/${model.id}`);
    }
  });
});
