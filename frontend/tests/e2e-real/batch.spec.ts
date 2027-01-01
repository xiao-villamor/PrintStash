/**
 * Applying one action to many models from the grid toolbar.
 *
 * A batch is the operation a user runs on forty selected cards without watching it, so
 * what matters here is that the whole thing lands or none of it does. The last test is
 * the important one: a viewer-role user's batch delete is rejected by the backend's
 * preflight and the model is **still there** afterwards — a half-applied batch would
 * leave a library in a state nobody asked for and no way to tell which half went.
 */
import { test, expect, authBundleFor, authedContext } from "./helpers";
import {
  createUser,
  grantCollection,
  openModelPage,
  createCollectionViaVault,
  ingestModelFixture,
  modelCard,
  uploadModel,
} from "./util";

// Batch move/tag/delete (new in 0.8.0). Models live in their own collection so
// "Select all on screen" is scoped to just them — the shared serial DB is never
// at risk of a batch op hitting another test's models.

test.describe("batch actions", () => {
  test("batch-tag and batch-delete two models from the toolbar", async ({ page }) => {
    const stamp = Date.now();
    const col = `e2e-batch-${stamp}`;
    const tag = `batch-tag-${stamp}`;
    const m1 = `e2e-batch-a-${stamp}`;
    const m2 = `e2e-batch-b-${stamp}`;

    await createCollectionViaVault(page, col);
    await ingestModelFixture(page, m1, "gcode", { collection: col });
    await ingestModelFixture(page, m2, "gcode", { collection: col });

    await page.goto(`/?c=${col}`);
    await expect(modelCard(page, m1)).toBeVisible();
    await expect(modelCard(page, m2)).toBeVisible();

    // The first card starts selection directly, without a separate mode control.
    await expect(page.getByRole("button", { name: "Done", exact: true })).toHaveCount(0);
    const firstChoice = page.getByRole("checkbox", { name: `Select ${m1}`, exact: true });
    await page.mouse.move(0, 0);
    await expect(firstChoice.locator("..")).toHaveCSS("opacity", "0");
    await modelCard(page, m1).hover();
    await expect(firstChoice.locator("..")).toHaveCSS("opacity", "1");
    await firstChoice.click();
    await expect(page).toHaveURL(new RegExp(`c=${col}`));
    await page.getByRole("button", { name: /Select all on screen \(2\)/ }).click();
    // Both the grid header and the floating toolbar say "2 selected" — either proves it.
    await expect(page.getByText("2 selected").first()).toBeVisible();

    // Batch tag → both Models persist the tag. exact: true — the shared
    // serial DB can carry tag chips from earlier tests whose accessible names
    // contain "Tag" as a substring (e.g. "e2e-view-tag-..."), which a
    // non-exact match here would collide with.
    await page.getByRole("button", { name: "Tag", exact: true }).click();
    const tagInput = page.getByPlaceholder("Search or create — press Enter");
    await tagInput.fill(tag);
    await tagInput.press("Enter");
    await page.getByRole("button", { name: "Apply" }).click();

    await page.goto(`/?c=${col}`);
    for (const name of [m1, m2]) {
      const href = await modelCard(page, name).getAttribute("href");
      const path = new URL(href!, page.url()).pathname;
      await expect
        .poll(async () => {
          const response = await page.request.get(`/api/v1${path}`);
          expect(response.ok()).toBeTruthy();
          return (await response.json()).tags;
        })
        .toContain(tag);
    }

    // Batch delete → both move to trash, collection empties.
    await modelCard(page, m1).hover();
    await page.getByRole("checkbox", { name: `Select ${m1}`, exact: true }).click();
    await page.getByRole("button", { name: /Select all on screen \(2\)/ }).click();
    // Match the action name exactly so "Delete collection" cannot collide,
    // regardless of where the responsive toolbar is positioned.
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    // The toolbar's button and the confirm modal both say "Delete" — scope to the modal.
    await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
    await expect(modelCard(page, m1)).toHaveCount(0);
    await expect(modelCard(page, m2)).toHaveCount(0);

    // Cleanup: purge both from the trash so the shared DB doesn't accumulate. The
    // e2e backend is wiped per run, so the only exact-"Delete" buttons here are the
    // two trash rows. Purge sequentially, waiting for the row count to drop each
    // time (robust against ordering and the busy-disable between clicks).
    await page.goto("/settings?section=trash");
    const purgeButtons = page.getByRole("button", { name: "Delete", exact: true });
    await expect(purgeButtons).toHaveCount(2);
    await purgeButtons.first().click();
    await page.getByRole("button", { name: "Delete forever" }).click();
    await expect(purgeButtons).toHaveCount(1);
    await purgeButtons.first().click();
    await page.getByRole("button", { name: "Delete forever" }).click();
    await expect(purgeButtons).toHaveCount(0);
  });

  test("undo of a batch delete brings both models back in one request", async ({ page }) => {
    const stamp = Date.now();
    const col = `e2e-batch-undelete-${stamp}`;
    const names = [`e2e-batch-undelete-a-${stamp}`, `e2e-batch-undelete-b-${stamp}`];
    await createCollectionViaVault(page, col);
    for (const name of names) await ingestModelFixture(page, name, "gcode", { collection: col });
    await page.goto(`/?c=${col}`);
    await modelCard(page, names[0]).hover();
    await page.getByRole("checkbox", { name: `Select ${names[0]}`, exact: true }).click();
    await page.getByRole("button", { name: /Select all on screen \(2\)/ }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
    for (const name of names) await expect(modelCard(page, name)).toHaveCount(0);
    const restores: string[] = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/restore")) restores.push(new URL(request.url()).pathname);
    });

    await page.getByRole("button", { name: "Undo" }).click();

    await expect(page.getByText("Models restored")).toBeVisible();
    for (const name of names) await expect(modelCard(page, name)).toBeVisible();
    expect(restores).toEqual(["/api/v1/models/batch/restore"]);
  });

  test("bulk-move a collection's models to another folder, then undo", async ({ page }) => {
    const stamp = Date.now();
    const source = `e2e-batch-move-src-${stamp}`;
    const dest = `e2e-batch-move-dst-${stamp}`;
    const model = `e2e-batch-move-model-${stamp}`;

    await createCollectionViaVault(page, source);
    await createCollectionViaVault(page, dest);
    await uploadModel(page, model, { collection: source });

    await page.goto(`/?c=${source}`);
    await expect(modelCard(page, model)).toBeVisible();
    await modelCard(page, model).hover();
    await page.getByRole("checkbox", { name: `Select ${model}`, exact: true }).click();
    await page.getByRole("button", { name: /Select all on screen \(1\)/ }).click();

    await page.getByRole("button", { name: "Move", exact: true }).click();
    const moveDialog = page.getByRole("dialog", { name: /^Move \d+ item/ });
    await expect(moveDialog).toBeVisible();
    await moveDialog.getByPlaceholder("Find destination").fill(dest);
    await moveDialog.getByRole("option", { name: new RegExp(`^${dest} `) }).click();
    await moveDialog.getByRole("button", { name: "Move here" }).click();

    await expect(modelCard(page, model)).toHaveCount(0);
    // `page.goto` is a hard navigation that would unmount the undo toast — use
    // the sidebar (client-side routing) to check the destination instead, so
    // the toast (and its "Undo" action) survives to be clicked below.
    await page.locator("aside").getByRole("treeitem", { name: dest, exact: true }).click();
    await expect(modelCard(page, model)).toBeVisible();

    // Undo restores it to the source collection.
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(modelCard(page, model)).toHaveCount(0);
    await page.locator("aside").getByRole("treeitem", { name: source, exact: true }).click();
    await expect(modelCard(page, model)).toBeVisible();
  });

  test("selects every match in one read, moves all but one, then undoes", async ({ page }) => {
    const stamp = Date.now();
    const source = `e2e-matching-src-${stamp}`;
    const dest = `e2e-matching-dst-${stamp}`;
    const names = ["a", "b", "c"].map((part) => `e2e-matching-${part}-${stamp}`);
    const [kept, ...moved] = names;

    await createCollectionViaVault(page, source);
    await createCollectionViaVault(page, dest);
    for (const name of names) await uploadModel(page, name, { collection: source });

    await page.goto(`/?c=${source}`);
    for (const name of names) await expect(modelCard(page, name)).toBeVisible();
    await modelCard(page, kept!).hover();
    const keptChoice = page.getByRole("checkbox", { name: `Select ${kept}`, exact: true });
    await keptChoice.click();
    const reads: string[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/models/browse")) reads.push(new URL(request.url()).pathname);
    });
    await page.getByRole("button", { name: "Select all matching items" }).click();
    await expect(page.getByText("3 selected").first()).toBeVisible();
    const listings = ["/api/v1/models/browse", "/api/v1/models/browse/selection"];
    expect(reads.filter((path) => listings.includes(path))).toEqual([
      "/api/v1/models/browse/selection",
    ]);
    await keptChoice.click();
    await expect(page.getByText("2 selected").first()).toBeVisible();

    await page.getByRole("button", { name: "Move", exact: true }).click();
    const moveDialog = page.getByRole("dialog", { name: /^Move \d+ item/ });
    await moveDialog.getByPlaceholder("Find destination").fill(dest);
    await moveDialog.getByRole("option", { name: new RegExp(`^${dest} `) }).click();
    await moveDialog.getByRole("button", { name: "Move here" }).click();
    for (const name of moved) await expect(modelCard(page, name)).toHaveCount(0);
    await expect(modelCard(page, kept!)).toBeVisible();

    await page.getByRole("button", { name: "Undo" }).click();
    for (const name of names) await expect(modelCard(page, name)).toBeVisible();
  });

  test("bulk-apply a revision label across selected G-code revisions", async ({ page }) => {
    const name = `e2e-batch-labels-${Date.now()}`;
    const label = `verified-${Date.now()}`;

    await ingestModelFixture(page, name, "gcode");
    await page.goto("/");
    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
    await expect(page.getByText("Rev 1", { exact: true }).first()).toBeVisible();

    await page.getByRole("button", { name: "Add revision", exact: true }).click();
    await page.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
      name: "rev2.gcode",
      mimeType: "text/plain",
      buffer: Buffer.from(`; second revision for ${name}\nG28\n`),
    });
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Add revision", exact: true })
      .click();
    await expect(page.getByText("Rev 2", { exact: true }).first()).toBeVisible();

    await page.getByRole("button", { name: "More actions for Rev 2", exact: true }).click();
    await page.getByRole("menuitem", { name: "Edit labels", exact: true }).click();
    await page.getByLabel("Select revision 1").check();
    await page.getByLabel("Select revision 2").check();
    await expect(page.getByText("2 selected")).toBeVisible();
    await page.getByPlaceholder("Label (blank clears)").fill(label);
    await page.getByRole("button", { name: "Apply label" }).click();

    const revisions = page.getByRole("list", { name: "Revisions", exact: true });
    await expect(revisions.getByText(label, { exact: true })).toHaveCount(2);
  });

  test("a batch delete from a viewer-role user is rejected by the backend preflight, leaving the model in place", async ({
    page,
    browser,
  }) => {
    const stamp = Date.now();
    const col = `e2e-batch-preflight-${stamp}`;
    const model = `e2e-batch-preflight-model-${stamp}`;
    const viewer = `e2e-batch-viewer-${stamp}`;
    const password = "userpass123";

    await createCollectionViaVault(page, col);
    await ingestModelFixture(page, model, "gcode", { collection: col });

    await createUser(page, { username: viewer, password });
    await grantCollection(page, col, viewer, "View");

    const bundle = await authBundleFor(viewer, password);
    const { context, page: viewerPage } = await authedContext(browser, bundle);
    try {
      await viewerPage.goto(`/?c=${col}`);
      await expect(modelCard(viewerPage, model)).toBeVisible();
      await modelCard(viewerPage, model).hover();
      await viewerPage.getByRole("checkbox", { name: `Select ${model}`, exact: true }).click();
      await viewerPage.getByRole("button", { name: /Select all on screen \(1\)/ }).click();
      await viewerPage.getByRole("button", { name: "Delete", exact: true }).click();
      await viewerPage
        .getByRole("dialog")
        .getByRole("button", { name: "Delete", exact: true })
        .click();

      // Rejected server-side — no toast.undo (that only fires on success), the
      // model is still present, and it survives a reload.
      await expect(viewerPage.getByRole("button", { name: "Undo" })).toHaveCount(0);
      await expect(modelCard(viewerPage, model)).toBeVisible();
      await viewerPage.reload();
      await expect(modelCard(viewerPage, model)).toBeVisible();
    } finally {
      await context.close();
    }
  });
});

// "Every model is preflighted; any missing or non-editable model rejects the
// whole request without writes" (backend/app/api/v1/models.py batch endpoints).
// A viewer-role user can still open the batch toolbar (it isn't role-gated in
// the UI), but the backend's all-or-nothing preflight must reject the request
// server-side and leave the model untouched.
