/**
 * Uploads that need a decision before anything in the Library changes.
 *
 * Bytes the Library already holds, bytes in the Trash, empty files and ZIPs whose
 * pieces share a name each stop at a question. These run against the real server
 * because the promise is about what did not change: the other Model, the Trash, and
 * the number of Models after a retry.
 */
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

import type { Locator } from "@playwright/test";
import { strToU8, zipSync } from "fflate";

import { authBundleFor, authedContext, expect, test, type Page } from "./helpers";
import {
  collapseNavigationSidebar,
  collectionAccess,
  completedJob,
  createCollectionViaVault,
  createUser,
  grantCollection,
  ingestModelFixture,
  modelCard,
  stlFor,
} from "./util";

const MESH_INPUT =
  'input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]';

const IMPACT = "**/api/v1/models/batch/trash-impact";

async function documentsNamed(page: Page, part: string): Promise<{ id: number; name: string }[]> {
  const documents: { id: number; name: string }[] = await (
    await page.request.get("/api/v1/documents")
  ).json();
  return documents.flatMap(({ id, name }) => (name.includes(part) ? [{ id, name }] : []));
}

async function openUpload(page: Page, view = "/?type=all"): Promise<Locator> {
  await page.goto(view);
  await collapseNavigationSidebar(page);
  await page.getByRole("main").getByRole("button", { name: "Upload", exact: true }).click();
  return page.getByRole("dialog", { name: "Upload model" });
}

const meshFile = (filename: string, content: string) => ({
  name: filename,
  mimeType: "model/stl",
  buffer: Buffer.from(content),
});

async function modelsNamed(page: Page, part: string): Promise<{ id: number; name: string }[]> {
  const models: { id: number; name: string }[] = await (
    await page.request.get("/api/v1/models?limit=100")
  ).json();
  return models.filter(({ name }) => name.includes(part));
}

async function editsOf(page: Page, id: number) {
  const model = await (await page.request.get(`/api/v1/models/${id}`)).json();
  const { name, tags, collection, edit_version, updated_at, files } = model;
  return { name, tags, collection, edit_version, updated_at, files: files.length };
}

async function reviewZip(
  page: Page,
  name: string,
  entries: Record<string, string>,
): Promise<Locator> {
  const upload = await openUpload(page);
  await upload.getByRole("tab", { name: "Bulk" }).click();
  await upload.locator('input[accept*=".zip"]').setInputFiles({
    name: `${name}.zip`,
    mimeType: "application/zip",
    buffer: Buffer.from(
      zipSync(
        Object.fromEntries(Object.entries(entries).map(([path, text]) => [path, strToU8(text)])),
      ),
    ),
  });
  await upload.getByRole("button", { name: "Prepare archive" }).click();
  await expect(upload).toHaveCount(0);
  await openReview(page);
  return page.getByRole("dialog", { name: "Choose ZIP files" });
}

async function openReview(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Notifications" }).click();
  await page.getByRole("button", { name: "Choose ZIP files" }).first().click({ timeout: 120_000 });
}

test.describe("upload decisions", () => {
  test("asks before adding identical bytes to another Model", async ({ page }) => {
    const name = `e2e-same-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [original] = await modelsNamed(page, name);
    const before = await editsOf(page, original.id);
    const dialog = await openUpload(page);
    await dialog.locator(MESH_INPUT).setInputFiles(meshFile("renamed.stl", stlFor(name)));
    await dialog.getByLabel("Model name").fill("My own name");
    await dialog.getByRole("button", { name: "Upload to Library" }).click();

    const review = page.getByRole("dialog", { name: "Already in your Library" });
    await expect(review.getByText(name, { exact: true })).toBeVisible();
    await expect(review).toHaveCSS("opacity", "1");
    await page.screenshot({ path: test.info().outputPath("known-file.png") });
    await review.getByRole("button", { name: "Back to upload" }).click();

    await expect(dialog.getByLabel("Model name")).toHaveValue("My own name");
    expect(await editsOf(page, original.id)).toEqual(before);
    expect(await modelsNamed(page, "My own name")).toEqual([]);
  });

  test("leaves a file in the Trash until the person restores it", async ({ page }) => {
    const name = `e2e-trashed-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [original] = await modelsNamed(page, name);
    await page.request.delete(`/api/v1/models/${original.id}`);
    const dialog = await openUpload(page);
    await dialog.locator(MESH_INPUT).setInputFiles(meshFile("again.stl", stlFor(name)));
    await dialog.getByRole("button", { name: "Upload to Library" }).click();

    const review = page.getByRole("dialog", { name: "Already in your Library" });
    await expect(review.getByText("Model in the Trash")).toBeVisible();
    await review.getByRole("button", { name: "Back to upload" }).click();
    expect(await modelsNamed(page, name)).toEqual([]);
    await dialog.getByRole("button", { name: "Upload to Library" }).click();
    await review.getByRole("button", { name: "Restore and use" }).click();

    await expect.poll(() => modelsNamed(page, name), { timeout: 60_000 }).toHaveLength(1);
    expect((await modelsNamed(page, name))[0].id).toBe(original.id);
  });

  test("refuses an empty file without losing the form", async ({ page }) => {
    const dialog = await openUpload(page);
    await dialog.locator(MESH_INPUT).setInputFiles(meshFile("empty.stl", ""));
    await dialog.getByLabel("Model name").fill("Kept name");

    await expect(dialog.getByRole("alert")).toContainText("empty.stl");
    await expect(dialog.getByRole("button", { name: "Upload to Library" })).toBeDisabled();
    await page.screenshot({ path: test.info().outputPath("empty-file.png") });
    await dialog.getByRole("button", { name: "Remove 3D model / resin slice" }).click();

    await expect(dialog.getByRole("alert")).toHaveCount(0);
    await expect(dialog.getByLabel("Model name")).toHaveValue("Kept name");
  });

  test("builds one set from a ZIP with pieces of the same name", async ({ page }) => {
    const name = `e2e-twins-${Date.now()}`;
    const review = await reviewZip(page, name, {
      "Left/bracket.stl": stlFor(`${name}-left`),
      "Right/bracket.stl": stlFor(`${name}-right`),
      [`${name}/lid.stl`]: stlFor(`${name}-lid`),
      "manual.txt": "Assemble it",
    });
    await review.getByRole("button", { name: "Select all 3 ZIP files" }).click();
    await review.getByRole("radio", { name: "Multipart Model" }).click();
    await review.getByRole("button", { name: /^Documents/ }).click();
    await review.getByRole("checkbox", { name: "manual.txt" }).click();
    await expect(review.getByLabel("Piece name: Left/bracket.stl")).toHaveValue("bracket (Left)");
    const destinations = review.getByRole("list", { name: "Where files will be saved" });
    await expect(destinations).toContainText(`${name} / Left`);
    await expect(destinations).not.toContainText(`${name} / ${name}`);

    await review.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.reload();
    await openReview(page);

    await expect(review.getByRole("status")).toHaveText("3 of 3 files selected");
    await expect(review.getByRole("radio", { name: "Multipart Model" })).toBeChecked();
    await page.screenshot({ path: test.info().outputPath("zip-reopened.png") });
    await review.getByRole("button", { name: "Import 3 selected" }).click();
    await page.getByRole("button", { name: "Notifications" }).click();
    await expect(page.getByRole("link", { name: "Open Multipart Model" })).toBeVisible({
      timeout: 60_000,
    });
    await expect(
      page.getByText("Guides attached to the Multipart Model, saved in the folder:"),
    ).toBeVisible();
    await page.screenshot({ path: test.info().outputPath("zip-summary.png") });
    const sets: { name: string; part_count: number; guide_count: number }[] = await (
      await page.request.get("/api/v1/multipart-models")
    ).json();
    expect(sets.filter((set) => set.name === name)).toMatchObject([
      { part_count: 3, guide_count: 1 },
    ]);
  });

  test("restores a ZIP piece from the Trash only after asking", async ({ page }) => {
    const name = `e2e-zip-trash-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [original] = await modelsNamed(page, name);
    await page.request.delete(`/api/v1/models/${original.id}`);
    const review = await reviewZip(page, `${name}-set`, {
      "lid.stl": stlFor(name),
      "arm.stl": stlFor(`${name}-arm`),
    });

    await review.getByRole("button", { name: "Select all 2 ZIP files" }).click();
    const warning = review.getByRole("region", { name: "1 selected file is in the Trash" });
    await expect(warning).toContainText(name);
    await expect(review.getByRole("button", { name: "Import 2 selected" })).toBeDisabled();
    await page.screenshot({ path: test.info().outputPath("zip-trash.png") });
    await warning
      .getByRole("checkbox", { name: "Restore from the Trash with this import" })
      .click();
    await review.getByRole("button", { name: "Import 2 selected" }).click();

    await expect
      .poll(async () => (await modelsNamed(page, name)).map(({ id }) => id), { timeout: 60_000 })
      .toContain(original.id);
  });

  test("offers another file for an empty ZIP piece", async ({ page }) => {
    const name = `e2e-zip-empty-${Date.now()}`;
    const review = await reviewZip(page, name, {
      "empty.stl": "",
      "arm.stl": stlFor(`${name}-arm`),
    });
    await review.getByRole("button", { name: "Select all 2 ZIP files" }).click();
    await review.getByRole("button", { name: "Import 2 selected" }).click();
    await page.getByRole("button", { name: "Notifications" }).click();

    const replace = page.getByRole("link", { name: "Upload a replacement" });
    await expect(replace).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText("Partially completed")).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry", exact: true })).toHaveCount(0);
    await page.screenshot({ path: test.info().outputPath("zip-replace.png") });
    await replace.click();
    await expect(page.getByRole("dialog", { name: "Upload model" })).toBeVisible();
  });

  test("uploads a folder into the Collection it is named after", async ({ page }) => {
    const stamp = Date.now();
    const label = `Piezas Únicas v1.2 ${stamp}`;
    const path = `piezas-unicas-v1-2-${stamp}`;
    const folder = test.info().outputPath(label);
    await mkdir(folder, { recursive: true });
    await writeFile(join(folder, `arm-${stamp}.stl`), stlFor(label));
    await createCollectionViaVault(page, label);
    const upload = await openUpload(page, `/?c=${path}`);
    await upload.getByRole("tab", { name: "Bulk" }).click();

    await upload.locator("input[webkitdirectory]").setInputFiles(folder);
    await upload.getByRole("radio", { name: "Import separate Models directly" }).click();

    const destinations = upload.getByRole("list", { name: "Where files will be saved" });
    await expect(destinations.getByRole("listitem")).toHaveText([new RegExp(`^${label}1 file$`)]);
    await page.screenshot({ path: test.info().outputPath("folder-destination.png") });
    await upload.getByRole("button", { name: /^Upload 1 / }).click();
    await expect.poll(() => modelsNamed(page, `arm-${stamp}`), { timeout: 60_000 }).toHaveLength(1);
    expect((await modelsNamed(page, `arm-${stamp}`))[0]).toMatchObject({ collection: path });
  });

  test("imports the guides of a ZIP without models", async ({ page }) => {
    const name = `e2e-guides-${Date.now()}`;
    const review = await reviewZip(page, name, { [`${name}.md`]: "# Guide" });
    await expect(
      review.getByText(
        "This ZIP has no 3D files. You can import its guides and images as Documents.",
      ),
    ).toBeVisible();
    await review.getByRole("checkbox", { name: `${name}.md` }).click();
    await page.screenshot({ path: test.info().outputPath("zip-guides.png") });
    await review.getByRole("button", { name: "Import 1 Document" }).click();

    await page.getByRole("button", { name: "Notifications" }).click();
    await page.getByRole("link", { name, exact: true }).click({ timeout: 60_000 });

    await expect(page).toHaveURL(/v=docs/);
    await expect(page.getByRole("main").getByText(`${name}.md`).first()).toBeVisible();
  });

  test("names the sets that lose a part before trashing it", async ({ page }) => {
    const name = `e2e-impact-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [model] = await modelsNamed(page, name);
    const created = await page.request.post("/api/v1/multipart-models", {
      data: { name: `${name}-set`, parts: [{ name: "Only", choices: [{ model_id: model.id }] }] },
    });
    expect(created.status()).toBe(201);
    await page.goto(`/models/${model.id}`);
    await collapseNavigationSidebar(page);

    await page.getByRole("button", { name: "More model actions", exact: true }).click();
    await page.getByRole("menuitem", { name: "Delete model", exact: true }).click();

    const confirmation = page.getByRole("dialog", { name: "Delete model?" });
    await expect(confirmation.getByText(`${name}-set`)).toBeVisible();
    await expect(confirmation.getByText("1 of 1 part available now, 0 afterwards")).toBeVisible();
    await page.screenshot({ path: test.info().outputPath("trash-impact.png") });
    await confirmation.getByRole("button", { name: "Cancel" }).click();
    expect(await modelsNamed(page, name)).toHaveLength(1);
  });

  test("waits for the affected sets before a Model can be trashed", async ({ page }) => {
    const name = `e2e-late-impact-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [model] = await modelsNamed(page, name);
    await page.request.post("/api/v1/multipart-models", {
      data: { name: `${name}-set`, parts: [{ name: "Only", choices: [{ model_id: model.id }] }] },
    });
    const late = Promise.withResolvers<void>();
    await page.route(IMPACT, async (route) => {
      await late.promise;
      await route.fulfill({ status: 503, json: { detail: "busy" } });
    });
    await page.goto(`/models/${model.id}`);
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "More model actions", exact: true }).click();
    await page.getByRole("menuitem", { name: "Delete model", exact: true }).click();
    const confirmation = page.getByRole("dialog", { name: "Delete model?" });
    const confirm = confirmation.getByRole("button", { name: "Delete", exact: true });

    await expect(confirmation.getByText("Checking which Multipart Models use this…")).toBeVisible();
    await expect(confirm).toBeDisabled();
    await expect(confirmation.getByRole("button", { name: "Cancel" })).toBeEnabled();
    await page.screenshot({ path: test.info().outputPath("impact-checking.png") });
    late.resolve();
    await expect(
      confirmation.getByText("Could not check which Multipart Models use this."),
    ).toBeVisible();
    await expect(confirm).toBeDisabled();
    await page.screenshot({ path: test.info().outputPath("impact-failed.png") });
    await page.unroute(IMPACT);
    await confirmation.getByRole("button", { name: "Retry" }).click();

    await expect(confirmation.getByText(`${name}-set`)).toBeVisible();
    await confirm.click();
    await expect.poll(() => modelsNamed(page, name)).toEqual([]);
  });

  test("waits for the affected sets before a selection can be trashed", async ({ page }) => {
    const name = `e2e-late-selection-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const late = Promise.withResolvers<void>();
    await page.route(IMPACT, async (route) => {
      await late.promise;
      await route.continue();
    });
    await page.goto("/?type=all");
    await collapseNavigationSidebar(page);
    await modelCard(page, name).hover();
    await page.getByRole("checkbox", { name: `Select ${name}`, exact: true }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    const confirmation = page.getByRole("dialog");
    const confirm = confirmation.getByRole("button", { name: "Delete", exact: true });
    await expect(confirm).toBeDisabled();

    await confirmation.getByRole("button", { name: "Cancel" }).click();
    await expect(confirmation).toHaveCount(0);
    expect(await modelsNamed(page, name)).toHaveLength(1);
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(confirm).toBeDisabled();
    late.resolve();

    await expect(confirm).toBeEnabled();
    await confirm.click();
    await expect.poll(() => modelsNamed(page, name)).toEqual([]);
  });

  test("retries only what a ZIP import left out", async ({ page }) => {
    const name = `e2e-zip-retry-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [lid] = await modelsNamed(page, name);
    const review = await reviewZip(page, `${name}-set`, {
      "lid.stl": stlFor(name),
      [`${name}-arm.stl`]: stlFor(`${name}-arm`),
      [`${name}-manual.txt`]: "Assemble it",
    });
    await review.getByRole("button", { name: "Select all 2 ZIP files" }).click();
    await review.getByRole("button", { name: /^Documents/ }).click();
    await review.getByRole("checkbox", { name: `${name}-manual.txt` }).click();
    const submit = review.getByRole("button", { name: "Import 2 selected" });
    await expect(submit).toBeEnabled();
    await page.request.delete(`/api/v1/models/${lid.id}`);
    await submit.click();
    await expect(review).toHaveCount(0);
    await page.reload();
    await page.getByRole("button", { name: "Notifications" }).click();
    await expect(page.getByText("Partially completed")).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText("lid.stl")).toBeVisible();
    await page.screenshot({ path: test.info().outputPath("zip-partial.png") });
    const imported = await modelsNamed(page, `${name}-arm`);
    const edits = await editsOf(page, imported[0].id);
    const guides = await documentsNamed(page, name);
    expect([imported.length, guides.length]).toEqual([1, 1]);
    await page.request.post(`/api/v1/models/${lid.id}/restore`);
    await page.reload();
    await page.getByRole("button", { name: "Notifications" }).click();

    await page.getByRole("button", { name: "Retry", exact: true }).click();

    await expect(page.getByText("Partially completed")).toHaveCount(0);
    await expect(page.getByText("3 succeeded, 1 deduplicated, 0 skipped, 0 failed")).toBeVisible({
      timeout: 60_000,
    });
    await page.screenshot({ path: test.info().outputPath("zip-retried.png") });
    expect((await modelsNamed(page, `${name}-arm`)).map(({ id }) => id)).toEqual([imported[0].id]);
    expect(await editsOf(page, imported[0].id)).toEqual(edits);
    expect(await documentsNamed(page, name)).toEqual(guides);
    expect((await modelsNamed(page, name)).map(({ id }) => id).toSorted()).toEqual(
      [lid.id, imported[0].id].toSorted(),
    );
    expect(edits.files).toBe(1);
    expect((await editsOf(page, lid.id)).files).toBe(1);
  });

  test("brings the cover back with its restored source file", async ({ page }) => {
    const name = `e2e-cover-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [model] = await modelsNamed(page, name);
    const cover = async () =>
      (await (await page.request.get(`/api/v1/models/${model.id}`)).json()).thumbnail_url;
    await expect.poll(cover, { timeout: 60_000 }).toBeTruthy();
    const before = await (await page.request.get(await cover())).body();
    await page.goto(`/models/${model.id}?tab=files`);
    await collapseNavigationSidebar(page);

    await page.getByRole("button", { name: `Actions for ${name}.stl` }).click();
    await page.getByRole("menuitem", { name: "Move to trash" }).click();
    await page
      .getByRole("dialog", { name: "Move source file to trash?" })
      .getByRole("button", { name: "Move to trash" })
      .click();
    await expect(page.getByRole("heading", { name: "Trashed source files" })).toBeVisible();
    expect(await cover()).toBeNull();
    await page.getByRole("button", { name: "Restore", exact: true }).click();

    await expect(page.getByRole("heading", { name: "Trashed source files" })).toHaveCount(0);
    await expect.poll(cover).toBeTruthy();
    expect((await (await page.request.get(await cover())).body()).equals(before)).toBe(true);
    await page.screenshot({ path: test.info().outputPath("cover-restored.png") });
  });

  test("offers a replacement for a damaged file", async ({ page }) => {
    const name = `e2e-damaged-${Date.now()}`;
    const accepted = await page.request.post("/api/v1/ingest/model", {
      multipart: {
        file: meshFile(`${name}.stl`, `solid ${name}\nfacet normal 0 0 1\nouter loop\nvertex`),
        model_name: name,
      },
    });
    await completedJob(page, accepted);
    const [model] = await modelsNamed(page, name);
    await page.goto(`/models/${model.id}?tab=files`);
    await collapseNavigationSidebar(page);

    const replace = page.getByRole("button", { name: "Upload a replacement" });
    await expect(replace.first()).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText("Geometry analysis is pending.")).toHaveCount(0);
    await page.screenshot({ path: test.info().outputPath("damaged-model.png") });
    await page.goto("/settings?section=work");
    await page.getByText("Show the files", { exact: true }).click();
    await expect(page.getByRole("link", { name, exact: true })).toBeVisible();
    await expect(page.getByText(/^Failed operations: \d+$/)).toBeVisible();
    await page.screenshot({ path: test.info().outputPath("damaged-work.png") });
  });

  test("recognises the same file in a new version", async ({ page }) => {
    const name = `e2e-version-${Date.now()}`;
    await ingestModelFixture(page, name, "stl");
    const [model] = await modelsNamed(page, name);
    await page.goto(`/models/${model.id}`);
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "New version", exact: true }).click();
    const dialog = page.getByRole("dialog");

    await dialog
      .locator('input[type="file"]')
      .first()
      .setInputFiles(meshFile("again.stl", stlFor(name)));

    await expect(dialog.getByRole("alert")).toContainText("v1");
    await expect(dialog.getByRole("button", { name: /^Create/ })).toBeDisabled();
    await page.screenshot({ path: test.info().outputPath("same-version.png") });
  });

  test("offers a Model the current filter hides", async ({ page }) => {
    const name = `e2e-hidden-${Date.now()}`;
    const dialog = await openUpload(page, "/?type=all&file_type=gcode&sort=name-asc");
    const view = new URL(page.url());
    await dialog.locator(MESH_INPUT).setInputFiles(meshFile(`${name}.stl`, stlFor(name)));
    await dialog.getByRole("button", { name: "Upload to Library" }).click();

    await expect(
      page.getByText("Created a new Model. This folder and its filters do not show it."),
    ).toBeVisible({ timeout: 60_000 });
    expect(new URL(page.url()).search).toBe(view.search);
    await page.screenshot({ path: test.info().outputPath("outside-view.png") });
    await page.getByRole("button", { name: "Open Model" }).click();
    await expect(page).toHaveURL(/\/models\/\d+/);
    await page.getByRole("banner").getByRole("link", { name: /back/i }).click();

    await expect(page).toHaveURL(
      ({ pathname, searchParams }) =>
        pathname === "/" &&
        searchParams.get("file_type") === "gcode" &&
        searchParams.get("sort") === "name-asc",
    );
  });

  test("tells a reader why nothing can be added", async ({ page, browser }) => {
    const stamp = Date.now();
    const shelf = `e2e-shelf-${stamp}`;
    const reader = { username: `reader-${stamp}`, password: `reader-pass-${stamp}` };
    await createCollectionViaVault(page, shelf);
    await ingestModelFixture(page, `${shelf}-part`, "gcode", { collection: shelf });
    await createUser(page, reader);
    await grantCollection(page, shelf, reader.username, "View");
    const { context, page: theirs } = await authedContext(
      browser,
      await authBundleFor(reader.username, reader.password),
    );

    await theirs.goto(`/?c=${shelf}`);
    await expect(modelCard(theirs, `${shelf}-part`)).toBeVisible();
    const main = theirs.getByRole("main");
    await expect(main.getByText("View only", { exact: true })).toBeVisible();
    await expect(main.getByRole("button", { name: "Upload", exact: true })).toHaveCount(0);
    await expect(theirs.getByRole("button", { name: "New collection" })).toHaveCount(0);
    await theirs.screenshot({ path: test.info().outputPath("view-only.png") });
    const refused = await theirs.request.post("/api/v1/ingest/model", {
      multipart: { file: meshFile("no.stl", stlFor("no")), collection: shelf },
    });
    expect(refused.status()).toBe(403);
    await collectionAccess(page, shelf)
      .getByRole("button", { name: /^Access to / })
      .click();
    await page.getByRole("menuitemradio", { name: /^Edit/ }).click();
    await expect(
      page.getByRole("button", { name: `Access to ${shelf}: Edit`, exact: true }),
    ).toBeVisible();
    await theirs.reload();
    await expect(main.getByRole("button", { name: "Upload", exact: true })).toBeEnabled({
      timeout: 60_000,
    });
    await context.close();
  });

  test("creates a folder from Home with the keyboard", async ({ page }) => {
    const name = `e2e-home-${Date.now()}`;
    await page.goto("/home");
    await page.getByRole("button", { name: "Toggle sidebar", exact: true }).click();
    const create = page.getByRole("button", { name: "New collection", exact: true });
    await create.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: "New collection", exact: true });
    await expect(dialog.getByRole("textbox", { name: "Name" })).toBeFocused();
    await page.keyboard.type(name);
    await page.keyboard.press("Enter");

    await expect(dialog).toHaveCount(0);
    const collections: { path: string }[] = await (
      await page.request.get("/api/v1/collections")
    ).json();
    expect(collections.map(({ path }) => path)).toContain(name);
  });
});
