/** Multipart groupings link existing Models without taking ownership of their files. */
import type { ModelPageRead, MultipartModelRead } from "../../src/types";
import { collapseNavigationSidebar, openModelPage } from "./util";
import { test, expect } from "./helpers";
import { createCollectionViaVault, modelCard, uploadModel } from "./util";

test.describe("multipart models", () => {
  test("finds a multipart set by a tag saved from the UI", async ({ page }) => {
    const stamp = Date.now();
    const title = `Bracket assembly ${stamp}`;
    const tag = `workshopquartz-${stamp}`;
    const created = await page.request.post("/api/v1/multipart-models", { data: { name: title } });
    expect(created.ok()).toBe(true);
    const set: MultipartModelRead = await created.json();
    const path = `/multipart-models/${set.id}`;
    try {
      await page.goto("/");
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: `Add tags to ${title}` }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("textbox", { name: "Find or create tag" }).fill(tag);
      await dialog.getByRole("button", { name: /^Create tag/ }).click();
      await dialog.getByRole("button", { name: "Save tags" }).click();
      await expect(dialog).toHaveCount(0);

      await page.goto("/");
      await page.getByRole("link", { name: "Search", exact: true }).click();
      const search = page.getByRole("searchbox", { name: "Search library", exact: true });
      await expect(search).toBeVisible();
      const [response] = await Promise.all([
        page.waitForResponse((candidate) => {
          const url = new URL(candidate.url());
          return url.pathname === "/api/v1/models/browse" && url.searchParams.get("q") === tag;
        }),
        search.fill(tag),
      ]);
      expect(response.ok()).toBe(true);
      expect((await response.json()).items).toEqual([
        expect.objectContaining({
          kind: "multipart",
          multipart: expect.objectContaining({ id: set.id }),
        }),
      ]);
      await expect(page.getByRole("link", { name: title, exact: true })).toBeVisible();
    } finally {
      await page.request.delete(`/api/v1${path}`);
    }
  });

  test("counts a tag used only on a different multipart set", async ({ page }) => {
    const stamp = Date.now();
    const tagged = await page.request.post("/api/v1/multipart-models", {
      data: { name: `Tagged assembly ${stamp}` },
    });
    const title = `Other assembly ${stamp}`;
    const other = await page.request.post("/api/v1/multipart-models", { data: { name: title } });
    expect(tagged.ok()).toBe(true);
    expect(other.ok()).toBe(true);
    const first: MultipartModelRead = await tagged.json();
    const second: MultipartModelRead = await other.json();
    const tag = `workshopquartz-${stamp}`;
    try {
      const updated = await page.request.put(`/api/v1/multipart-models/${first.id}/tags`, {
        data: { tags: [tag] },
      });
      expect(updated.ok()).toBe(true);
      await page.goto("/");
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: `Add tags to ${title}` }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("textbox", { name: "Find or create tag" }).fill(tag);
      await expect(dialog.getByText("1 model", { exact: true })).toBeVisible();
    } finally {
      await page.request.delete(`/api/v1/multipart-models/${first.id}`);
      await page.request.delete(`/api/v1/multipart-models/${second.id}`);
    }
  });

  test("preserves Models plus G-code after grouping deletion", async ({ page }) => {
    const stamp = Date.now();
    const base = `e2e-base-${stamp}`;
    const short = `e2e-handle-short-${stamp}`;
    const long = `e2e-handle-long-${stamp}`;
    const group = `e2e-multipart-${stamp}`;

    await uploadModel(page, base, { mesh: true, gcode: true });
    await uploadModel(page, short, { mesh: true, gcode: true });
    await uploadModel(page, long, { mesh: true, gcode: true });

    await page.goto("/");
    await page.getByRole("button", { name: "New multipart set" }).first().click();
    await page.getByLabel("Name", { exact: true }).fill(group);
    await page.getByRole("button", { name: "Create multipart set" }).click();

    await page.getByRole("button", { name: "Add a part" }).click();
    await page
      .getByRole("dialog", { name: "Choose existing models" })
      .getByRole("textbox", { name: "Search existing models" })
      .fill(base);
    await page.getByRole("button", { name: new RegExp(base) }).click();
    await page.getByRole("button", { name: "Add parts (1)" }).click();
    await page.getByRole("button", { name: "Add another part" }).click();
    await page
      .getByRole("dialog", { name: "Choose existing models" })
      .getByRole("textbox", { name: "Search existing models" })
      .fill(short);
    await page.getByRole("button", { name: new RegExp(short) }).click();
    await page.getByRole("button", { name: "Add parts (1)" }).click();
    await page.locator("fieldset").nth(1).getByRole("button", { name: "Add variant" }).click();
    await page
      .getByRole("dialog", { name: "Choose existing models" })
      .getByRole("textbox", { name: "Search existing models" })
      .fill(long);
    await page.getByRole("button", { name: new RegExp(long) }).click();
    await page.getByRole("button", { name: "Add variants (1)" }).click();
    await page
      .locator('input[type="file"][accept="image/png,image/jpeg,image/webp"]')
      .setInputFiles({
        name: "multipart-cover.png",
        mimeType: "image/png",
        buffer: Buffer.from(
          "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADED76LAAAAFklEQVR4nGOM6rn0nwEPYMInOXwUAADOOgLHyCTqtwAAAABJRU5ErkJggg==",
          "base64",
        ),
      });
    await expect(page.getByText("Uploaded from your computer")).toBeVisible();
    // The cover is an independent write. Wait for its acknowledgement before
    // submitting the composition, then prove that write reached persistence.
    await expect(page.getByText("Cover image uploaded", { exact: true })).toBeVisible();
    const save = page.getByRole("button", { name: "Save changes" });
    await expect(save).toBeEnabled();
    const compositionPath = `/api/v1${new URL(page.url()).pathname}`;
    const saving = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === compositionPath &&
        response.request().method() === "PUT",
    );
    await save.focus();
    await save.press("Enter");
    const receipt = await saving;
    expect(receipt.ok(), await receipt.text()).toBe(true);
    const persisted: MultipartModelRead = await receipt.json();
    expect(persisted.parts).toHaveLength(2);
    expect(persisted.cover_image_uploaded).toBe(true);
    await expect(page.getByRole("button", { name: "Edit multipart set" })).toBeVisible();
    await expect(page.getByText("Changes saved")).toBeVisible();
    const uploadedCover = page.getByRole("img", { name: group });
    await expect(uploadedCover).toBeVisible();
    await expect
      .poll(() =>
        uploadedCover.evaluate((element) =>
          element instanceof HTMLImageElement ? element.naturalWidth : 0,
        ),
      )
      .toBeGreaterThan(0);
    await expect(page.getByText("Choose one").first()).toBeVisible();

    await page.getByRole("button", { name: "Edit multipart set" }).click();
    await page.locator('input[type="file"][accept*=".pdf"]').setInputFiles({
      name: "assembly.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# Assembly\n\nFit the base before the handle."),
    });
    await expect(page.getByRole("link", { name: "assembly" })).toBeVisible();

    await page.goto("/");
    await expect(page.getByRole("link", { name: group })).toBeVisible();
    await page.getByRole("button", { name: `Add ${group} to favorites` }).click();
    await page.getByRole("button", { name: `Add tags to ${group}` }).click();
    const tagsDialog = page.getByRole("dialog");
    const setTag = `assembly-${stamp}`;
    await tagsDialog.getByRole("textbox", { name: "Find or create tag" }).fill(setTag);
    await tagsDialog.getByRole("button", { name: /^Create tag/ }).click();
    await tagsDialog.getByRole("button", { name: "Save tags" }).click();
    await expect(page.getByText(setTag.toUpperCase())).toBeVisible();
    await expect(modelCard(page, base)).toBeVisible();
    await page.goto("/?type=multipart");
    await expect(page).toHaveURL(/type=multipart/);
    await expect(modelCard(page, base)).toHaveCount(0);
    await page.goto("/?favorites=true");
    await expect(page.getByRole("link", { name: group })).toBeVisible();
    await page.goto("/?type=all");
    await expect(modelCard(page, base)).toBeVisible();
    await expect(modelCard(page, short)).toBeVisible();
    await expect(modelCard(page, long)).toBeVisible();

    await page.getByRole("link", { name: group }).click();
    const aggregateUrl = page.url();
    await page.getByRole("link", { name: new RegExp(short) }).click();
    await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
    await expect(page.getByText("Rev 1", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Recommended", { exact: true }).first()).toBeVisible();

    await page.goto(aggregateUrl);
    await page.getByRole("button", { name: "Edit multipart set" }).click();
    await expect(page.getByText("Uploaded from your computer")).toBeVisible();
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await page.getByRole("button", { name: "Move to Trash", exact: true }).click();
    const trash = page.getByRole("dialog", { name: "Move this multipart set to Trash?" });
    await expect(trash).toContainText("models, files, revisions and guides stay");
    await trash.getByRole("button", { name: "Move to Trash", exact: true }).click();
    await expect(page).toHaveURL(/\?type=all/);
    await expect(modelCard(page, base)).toBeVisible();
    await expect(modelCard(page, short)).toBeVisible();
    await expect(modelCard(page, long)).toBeVisible();
  });
  test("shows a set once beside the single Models of its collection", async ({ page }) => {
    const stamp = Date.now();
    const tools = `tools-${stamp}`;
    const gauge = `gauge-${stamp}`;
    const leaves = [`leaf-r5-${stamp}`, `leaf-r10-${stamp}`];
    const caliper = `caliper-${stamp}`;
    await createCollectionViaVault(page, tools);
    for (const name of [...leaves, caliper])
      await uploadModel(page, name, { mesh: true, gcode: false, collection: tools });
    const listed = await page.request.get("/api/v1/models/page", { params: { collection: tools } });
    expect(listed.ok()).toBe(true);
    const { items }: ModelPageRead = await listed.json();
    const members = items.filter((model) => leaves.includes(model.name));
    const created = await page.request.post("/api/v1/multipart-models", {
      data: { name: gauge, collection_id: members[0].collection_id },
    });
    expect(created.ok(), await created.text()).toBe(true);
    const set: MultipartModelRead = await created.json();
    const assigned = await page.request.put(`/api/v1/multipart-models/${set.id}`, {
      data: {
        parts: members.map((model) => ({ name: model.name, choices: [{ model_id: model.id }] })),
      },
    });
    expect(assigned.ok(), await assigned.text()).toBe(true);

    await page.goto(`/?c=${encodeURIComponent(tools)}&type=all`);
    await expect(modelCard(page, leaves[0])).toBeVisible();
    await page
      .getByRole("combobox", { name: "Library view", exact: true })
      .selectOption({ label: "Sets and single models" });

    await expect(page).toHaveURL(/type=grouped/);
    await expect(modelCard(page, leaves[0])).toHaveCount(0);
    await expect(modelCard(page, leaves[1])).toHaveCount(0);
    await expect(modelCard(page, caliper)).toBeVisible();
    await expect(
      page.getByRole("main").getByRole("link", { name: gauge, exact: true }),
    ).toBeVisible();
    const folder = page.locator("aside").getByRole("treeitem", { name: tools, exact: true });
    await expect(folder).toHaveAttribute("aria-description", `${tools} · 2 items shown`);

    const removed = await page.request.delete(`/api/v1/multipart-models/${set.id}`);
    expect(removed.ok()).toBe(true);
    await page.reload();
    await expect(modelCard(page, leaves[0])).toBeVisible();
    await expect(modelCard(page, leaves[1])).toBeVisible();
  });
  test("keeps a shared Model independently accessible", async ({ page }) => {
    const stamp = Date.now();
    const base = `e2e-shared-model-${stamp}`;
    const group = `e2e-first-set-${stamp}`;
    const secondGroup = `e2e-second-set-${stamp}`;
    await uploadModel(page, base, { mesh: true, gcode: true });
    // Upload completion precedes the background search projection. Establish
    // searchable setup before the picker can cache an empty result for this name.
    await expect
      .poll(
        async () => {
          const response = await page.request.get("/api/v1/models/page", {
            params: { q: base },
          });
          expect(response.ok()).toBe(true);
          const result: ModelPageRead = await response.json();
          return result.items.map((model) => model.name);
        },
        { timeout: 30_000 },
      )
      .toContain(base);

    await page.getByRole("button", { name: "New multipart set" }).first().click();
    const create = page.getByRole("dialog", { name: "New multipart set", exact: true });
    await create.getByLabel("Name", { exact: true }).fill(group);
    await create.getByRole("textbox", { name: "Search existing models" }).fill(base);
    await create.getByRole("button", { name: base, exact: true }).click();
    await expect(create.getByRole("status").filter({ hasText: /^1 selected$/ })).toBeVisible();
    await create.getByRole("button", { name: "Create multipart set" }).click();
    await expect(page.getByRole("heading", { name: group, exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: new RegExp(base) })).toBeVisible();

    await page.goto("/?type=all");
    await page.getByRole("button", { name: "New multipart set" }).first().click();
    await page.getByLabel("Name", { exact: true }).fill(secondGroup);
    await page.getByRole("button", { name: "Create multipart set" }).click();
    await page.getByRole("button", { name: "Add a part" }).click();
    await page
      .getByRole("dialog", { name: "Choose existing models" })
      .getByRole("textbox", { name: "Search existing models" })
      .fill(base);
    await page.getByRole("button", { name: new RegExp(base) }).click();
    await page.getByRole("button", { name: "Add parts (1)" }).click();
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Changes saved")).toBeVisible();

    await page.goto("/?type=all");
    await expect(modelCard(page, base)).toHaveCount(1);
    await expect(page.getByRole("link", { name: group, exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: secondGroup, exact: true })).toBeVisible();
    await openModelPage(page, base);
    await expect(page.getByRole("heading", { name: base, exact: true })).toBeVisible();
    await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
    await expect(page.getByText("Rev 1", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Recommended", { exact: true }).first()).toBeVisible();
    await page.goBack();
    await expect(page).toHaveURL(/type=all/);
    await expect(modelCard(page, base)).toHaveCount(1);

    await page.goto("/?type=multipart");
    await expect(page).toHaveURL(/type=multipart/);
    await expect(modelCard(page, base)).toHaveCount(0);
    await expect(page.getByRole("link", { name: secondGroup, exact: true })).toBeVisible();
    await page.getByRole("link", { name: group, exact: true }).click();
    const detailUrl = page.url();
    await expect(page.getByRole("heading", { name: group, exact: true })).toBeVisible();
    await page.goBack();
    await expect(page).toHaveURL(/type=multipart/);
    await expect(page.getByRole("link", { name: group, exact: true })).toBeVisible();
    await expect(modelCard(page, base)).toHaveCount(0);
    await page.goForward();
    await expect(page).toHaveURL(detailUrl);
    await expect(page.getByRole("heading", { name: group, exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Move to Trash", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Move to Trash" }).click();
    await page.getByRole("link", { name: secondGroup, exact: true }).click();
    await page.getByRole("button", { name: "Move to Trash", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Move to Trash" }).click();
    await page.goto("/?type=all");
    await expect(modelCard(page, base)).toHaveCount(1);
  });
  test("builds multiple parts while browsing collections", async ({ page }) => {
    const stamp = Date.now();
    const folder = `picker-${stamp}`;
    const first = `base-${stamp}`;
    const second = `body-${stamp}`;
    const group = `kit-${stamp}`;

    await createCollectionViaVault(page, folder);
    await uploadModel(page, first, { collection: folder });
    await uploadModel(page, second, { collection: folder });
    await page.goto("/");
    await page.getByRole("button", { name: "New multipart set" }).first().click();
    await page.getByLabel("Name", { exact: true }).fill(group);
    await page.getByRole("button", { name: "Create multipart set" }).click();
    await page.getByRole("button", { name: "Add a part" }).click();
    const picker = page.getByRole("dialog", { name: "Choose existing models" });
    await picker.getByRole("button", { name: folder, exact: true }).click();
    await picker.getByRole("button", { name: new RegExp(first) }).click();
    await picker.getByRole("textbox", { name: "Search existing models" }).fill(second);
    await picker.getByRole("button", { name: new RegExp(second) }).click();
    await picker.getByRole("button", { name: "Add parts (2)" }).click();
    await expect(page.getByLabel("Part name", { exact: true })).toHaveCount(2);
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Changes saved")).toBeVisible();
    await page.reload();
    await expect(page.getByRole("link", { name: new RegExp(first) })).toBeVisible();
    await expect(page.getByRole("link", { name: new RegExp(second) })).toBeVisible();

    await page.getByRole("button", { name: "Move to Trash", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Move to Trash" }).click();
    await page.goto(`/?c=${folder}`);
    const sidebar = page.locator("aside");
    const label = sidebar.getByRole("treeitem", { name: folder, exact: true });
    await label.focus();
    await label
      .locator("..")
      .getByRole("button", { name: "Delete collection", exact: true })
      .click();
    await sidebar.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(label).toHaveCount(0);
  });
});

test.describe("Multipart auxiliary editing", () => {
  test("recovers auxiliary conflicts without rebasing the composition draft", async ({ page }) => {
    const api = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}`;
    const name = `e2e-multipart-review-${Date.now()}`;
    const localTag = `${name}-local-tag`;
    const competingTag = `${name}-competing-tag`;
    const member = `${name}-body`;
    await uploadModel(page, member);
    const memberHref = await modelCard(page, member).getAttribute("href");
    if (!memberHref) throw new Error("Uploaded Model has no link");
    const memberId = Number(new URL(memberHref, page.url()).pathname.split("/").at(-1));
    const created = await page.request.post(`${api}/api/v1/multipart-models`, {
      data: {
        name,
        parts: [{ name: "Body", choices: [{ model_id: memberId }] }],
      },
    });
    expect(created.status(), await created.text()).toBe(201);
    const initial: MultipartModelRead = await created.json();
    const path = `/api/v1/multipart-models/${initial.id}`;
    try {
      // ── Open a composition draft, then race a second editor's tag write ──
      await page.goto(`/multipart-models/${initial.id}`);
      await page.getByRole("button", { name: "Edit multipart set" }).click();
      await page.getByRole("textbox", { name: "Name", exact: true }).fill("My unsaved composition");
      await page.getByRole("button", { name: "Add tags" }).click();
      // The dialog label reflects the composition draft's title at opening.
      const tagDialog = page.getByRole("dialog");
      await tagDialog.getByRole("textbox", { name: "Find or create tag" }).fill(localTag);
      await tagDialog.getByRole("button", { name: "Create tag" }).click();
      const competing = await page.request.put(`${api}${path}/tags`, {
        headers: {
          "If-Match": `"multipart-${initial.id}-e${initial.edit_epoch}-v${initial.edit_version}"`,
          "X-PrintStash-Edit-Contract": "conditional-v1",
        },
        data: { tags: [competingTag] },
      });
      expect(competing.ok(), await competing.text()).toBe(true);
      const latest: MultipartModelRead = await competing.json();
      const tagConflict = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${path}/tags` &&
          response.request().method() === "PUT",
      );
      await tagDialog.getByRole("button", { name: "Save tags" }).click();
      expect((await tagConflict).status()).toBe(412);
      await expect(tagDialog.getByRole("button", { name: "Save tags" })).toBeDisabled();
      await tagDialog.getByRole("button", { name: "Review latest version" }).click();
      await expect(tagDialog.getByRole("region", { name: "Latest saved version" })).toContainText(
        competingTag,
      );
      const tagConfirmed = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${path}/tags` &&
          response.request().method() === "PUT",
      );
      await tagDialog.getByRole("button", { name: "Save my draft against this version" }).click();
      const tagReceipt = await tagConfirmed;
      expect(tagReceipt.ok()).toBe(true);
      expect(await tagReceipt.request().headerValue("If-Match")).toBe(
        `"multipart-${initial.id}-e${latest.edit_epoch}-v${latest.edit_version}"`,
      );
      await expect(tagDialog).toHaveCount(0);
      await expect(page.getByRole("textbox", { name: "Name", exact: true })).toHaveValue(
        "My unsaved composition",
      );

      // ── The old composition base also requires explicit cover review ──
      const coverConflict = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${path}/cover` &&
          response.request().method() === "PUT",
      );
      await page.getByLabel("Upload image", { exact: true }).setInputFiles({
        name: "reviewed-cover.png",
        mimeType: "image/png",
        buffer: Buffer.from(
          "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADED76LAAAAFklEQVR4nGOM6rn0nwEPYMInOXwUAADOOgLHyCTqtwAAAABJRU5ErkJggg==",
          "base64",
        ),
      });
      expect((await coverConflict).status()).toBe(412);
      await page.getByRole("button", { name: "Review latest version" }).click();
      const coverConfirmed = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${path}/cover` &&
          response.request().method() === "PUT",
      );
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "Save my draft against this version" })
        .click();
      const coverReceipt = await coverConfirmed;
      expect(coverReceipt.ok()).toBe(true);
      const tagged: MultipartModelRead = await tagReceipt.json();
      expect(await coverReceipt.request().headerValue("If-Match")).toBe(
        `"multipart-${initial.id}-e${tagged.edit_epoch}-v${tagged.edit_version}"`,
      );
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await expect(page.getByText("Uploaded from your computer")).toBeVisible();

      // ── Auxiliary confirmation never silently rebases the composition ──
      const compositionConflict = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === path && response.request().method() === "PUT",
      );
      await page.getByRole("button", { name: "Save changes" }).click();
      const rejected = await compositionConflict;
      expect(rejected.status()).toBe(412);
      expect(await rejected.request().headerValue("If-Match")).toBe(
        `"multipart-${initial.id}-e${initial.edit_epoch}-v${initial.edit_version}"`,
      );
      await expect(page.getByRole("textbox", { name: "Name", exact: true })).toHaveValue(
        "My unsaved composition",
      );
      const persisted: MultipartModelRead = await (await page.request.get(`${api}${path}`)).json();
      expect(persisted.name).toBe(name);
      expect(persisted.tags).toEqual([localTag]);
      expect(persisted.cover_image_uploaded).toBe(true);
      await page.reload();
      await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
    } finally {
      const removed = await page.request.delete(`${api}${path}`);
      expect(removed.ok(), await removed.text()).toBe(true);
      expect((await page.request.delete(`/api/v1/models/${memberId}`)).status()).toBe(204);
    }
  });
});

test.describe("Multipart selection", () => {
  for (const viewport of [
    { label: "desktop", width: 1440, height: 1000 },
    { label: "mobile", width: 390, height: 844 },
  ]) {
    test(`deletes a selected set from ${viewport.label}`, async ({ page }, testInfo) => {
      const api = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}/api/v1`;
      const name = `selection-${viewport.label}-${Date.now()}`;
      await uploadModel(page, name, { mesh: true, gcode: true });
      const href = await modelCard(page, name).getAttribute("href");
      if (!href) throw new Error("Uploaded Model has no link");
      const modelId = Number(new URL(href, page.url()).pathname.split("/").pop());
      const response = await page.request.post(`${api}/multipart-models`, {
        data: {
          name: `${name}-set`,
          parts: [{ name: "Body", quantity: 2, choices: [{ model_id: modelId }] }],
        },
      });
      expect(response.status()).toBe(201);
      const set: MultipartModelRead = await response.json();
      try {
        await page.setViewportSize({ width: viewport.width, height: viewport.height });
        await page.goto(`/multipart-models/${set.id}`);
        await expect(
          page.getByRole("button", { name: "Move to Trash", exact: true }),
        ).toBeVisible();
        await page.screenshot({
          path: testInfo.outputPath(`multipart-detail-${viewport.label}.png`),
          fullPage: true,
        });
        await page.getByRole("link", { name: "Create build", exact: true }).click();
        await expect(page.getByLabel("Build name")).toHaveValue(set.name);
        await expect(page.getByRole("region", { name: "Source multipart set" })).toContainText(
          "Body",
        );
        await expect(page.getByRole("link", { name: "Cancel", exact: true })).toBeVisible();
        await page.screenshot({
          path: testInfo.outputPath(`build-create-${viewport.label}.png`),
          fullPage: true,
        });
        await page.getByRole("link", { name: "Cancel", exact: true }).click();
        await page.getByRole("link", { name: "Build history", exact: true }).click();
        await expect(page.getByRole("checkbox", { name: "Show archived builds" })).toBeVisible();
        await page.screenshot({
          path: testInfo.outputPath(`build-history-${viewport.label}.png`),
          fullPage: true,
        });
        await page.goto(`/?type=multipart&q=${encodeURIComponent(set.name)}`);
        const checkbox = page.getByRole("checkbox", { name: `Select ${set.name}`, exact: true });
        await expect(page.getByRole("link", { name: set.name, exact: true })).toBeVisible();
        if (viewport.label === "desktop")
          await page.getByRole("link", { name: set.name, exact: true }).hover();
        await checkbox.check();
        await expect(checkbox).toBeChecked();
        await page.screenshot({
          path: testInfo.outputPath(`multipart-selected-${viewport.label}.png`),
          fullPage: true,
        });
        await page.getByRole("button", { name: "Delete", exact: true }).click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toContainText("models, files, revisions and guides stay");
        await dialog.getByRole("button", { name: "Delete", exact: true }).click();
        await expect(page.getByRole("link", { name: set.name, exact: true })).toHaveCount(0);
        expect((await page.request.get(`${api}/multipart-models/${set.id}`)).status()).toBe(404);
        await page.goto("/settings?section=trash");
        const trashedSet = page.getByRole("checkbox", {
          name: `Select deleted multipart set ${set.name}`,
          exact: true,
        });
        await expect(trashedSet).toBeVisible();
        await trashedSet.check();
        await page.getByRole("button", { name: "Restore selected", exact: true }).click();
        await expect(trashedSet).toHaveCount(0);
        await page.goto(`/multipart-models/${set.id}`);
        await expect(page.getByRole("heading", { name: set.name, exact: true })).toBeVisible();
        await expect(
          page
            .getByRole("region", { name: "Body", exact: true })
            .getByRole("link", { name: new RegExp(`^${name}\\b`) }),
        ).toBeVisible();
        await page.goto(`/models/${modelId}`);
        await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
        await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
        await expect(page.getByText("Rev 1", { exact: true }).first()).toBeVisible();
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
        ).toBe(true);
      } finally {
        await page.request.delete(`${api}/multipart-models/${set.id}`);
        await page.request.delete(`${api}/multipart-models/${set.id}/purge`);
        await page.request.delete(`${api}/models/${modelId}`);
      }
    });
  }
});
