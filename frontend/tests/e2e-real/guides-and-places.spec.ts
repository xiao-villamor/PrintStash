/**
 * Where a person was, and what they had written, survive what happens around them.
 *
 * Guides: two tabs edit one guide, a tab closes with text in it, and a link points at a
 * section. Places: a folder keeps its scope through a reload and Back, a saved view
 * follows its folder after a rename even when another folder takes the old name, and a
 * word is found however it is accented. Each needs the real server and the real history.
 */
import { test, expect, type Page } from "./helpers";
import { collapseNavigationSidebar, gcodeFor, ingestModelFixture } from "./util";

const STAMP = Date.now();

type Fields = Record<string, string | number | null>;

async function created(
  page: Page,
  path: string,
  data: Record<string, Fields[string] | Fields>,
): Promise<{ id: number }> {
  const receipt = await page.request.post(`/api/v1/${path}`, { data });
  expect(receipt.ok(), await receipt.text()).toBe(true);
  return receipt.json();
}
const folder = (page: Page, name: string, parent_id: number | null = null) =>
  created(page, "collections", { name, parent_id });
const guide = (page: Page, name: string, body: string, collection_id: number | null = null) =>
  created(page, "documents", { name, body, collection_id });

async function savedGuide(page: Page, id: number) {
  return (await page.request.get(`/api/v1/documents/${id}`)).json();
}

async function write(page: Page, text: string) {
  await page.getByRole("tab", { name: "Edit", exact: true }).click();
  await page.getByRole("textbox", { name: "Markdown source" }).fill(text);
}

test.describe("a guide being written", () => {
  test("keeps separate edits saved from two tabs", async ({ page, context }) => {
    const { id } = await guide(page, `guide-two-tabs-${STAMP}`, "First paragraph.");
    const other = await context.newPage();
    await page.goto(`/documents/${id}`);
    await other.goto(`/documents/${id}`);
    await write(page, "First paragraph.\n\nAdded by the first tab.");
    await other.getByRole("tab", { name: "Edit", exact: true }).click();
    await other.getByRole("textbox", { name: "Document name" }).fill(`guide-renamed-${STAMP}`);

    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("textbox", { name: "Markdown source" })).toBeHidden();
    await expect(page.getByText("Added by the first tab.")).toBeVisible();
    await other.getByRole("button", { name: "Save", exact: true }).click();

    await expect(other.getByRole("textbox", { name: "Markdown source" })).toBeHidden();
    await expect(other.getByText("Added by the first tab.")).toBeVisible();
    expect(await savedGuide(page, id)).toMatchObject({
      name: `guide-renamed-${STAMP}`,
      body: "First paragraph.\n\nAdded by the first tab.",
    });
    await other.close();
  });

  test("asks before Back drops the text", async ({ page }) => {
    const { id } = await guide(page, `guide-leaving-${STAMP}`, "Saved text");
    await page.goto("/");
    await page.goto(`/documents/${id}`);
    await write(page, "Text not saved yet");

    await page.getByRole("tab", { name: "Preview", exact: true }).click();
    await expect(page.getByText("Text not saved yet")).toBeVisible();
    await page.getByRole("link", { name: "PrintStash" }).first().click();
    const dialog = page.getByRole("dialog", { name: "Save your changes before leaving?" });
    await dialog.getByRole("button", { name: "Keep editing" }).click();
    await expect(page).toHaveURL(new RegExp(`/documents/${id}`));

    await page.getByRole("link", { name: "PrintStash" }).first().click();
    await dialog.getByRole("button", { name: "Save and leave" }).click();
    await expect(page).not.toHaveURL(/documents/);
    expect(await savedGuide(page, id)).toMatchObject({ body: "Text not saved yet" });
  });

  test("offers the text of a tab that closed", async ({ page, context }) => {
    const { id } = await guide(page, `guide-closed-${STAMP}`, "Saved text");
    await page.goto("/");
    const lost = await context.newPage();
    await lost.goto(`/documents/${id}`);
    await write(lost, "Text of the closed tab");
    await lost.waitForTimeout(1_000);
    await lost.close();

    await page.goto(`/documents/${id}`);
    await page.getByRole("button", { name: "Recover draft" }).click();

    await expect(page.getByRole("textbox", { name: "Markdown source" })).toHaveValue(
      "Text of the closed tab",
    );
    expect(await savedGuide(page, id)).toMatchObject({ body: "Saved text" });
  });

  test("survives a discard made in another tab", async ({ page, context }) => {
    const { id } = await guide(page, `guide-other-tab-${STAMP}`, "Saved text");
    await page.goto("/");
    await page.goto(`/documents/${id}`);
    await write(page, "Text still open in its tab");
    await page.waitForTimeout(1_000);
    const other = await context.newPage();
    await other.goto(`/documents/${id}`);

    await other.getByRole("button", { name: "Discard draft" }).click();
    await expect(other.getByRole("button", { name: "Recover draft" })).toHaveCount(0);
    await expect(page.getByRole("textbox", { name: "Markdown source" })).toHaveValue(
      "Text still open in its tab",
    );
    await page.close();

    await other.reload();
    await other.getByRole("button", { name: "Recover draft" }).click();
    await expect(other.getByRole("textbox", { name: "Markdown source" })).toHaveValue(
      "Text still open in its tab",
    );
  });

  test("opens a section in the same tab, where Back returns", async ({ page, context }) => {
    const filler = Array.from({ length: 60 }, (_, line) => `Line ${line}`).join("\n\n");
    const { id } = await guide(
      page,
      `guide-anchors-${STAMP}`,
      `[Go to the setting](#ajuste)\n\n${filler}\n\n## Ajuste\n\nTighten it.\n\n## Ajuste\n\nAgain.\n\n${filler}`,
    );
    await page.goto(`/documents/${id}`);
    const pages = context.pages().length;

    await page.getByRole("link", { name: "Go to the setting" }).click();

    await expect(page).toHaveURL(/#ajuste$/);
    await expect(page.getByText("Tighten it.")).toBeInViewport();
    expect(context.pages()).toHaveLength(pages);
    await page.goBack();
    await expect(page.getByRole("link", { name: "Go to the setting" })).toBeInViewport();

    await page.goto("/");
    await page.goto(`/documents/${id}#ajuste-1`);
    await expect(page.getByText("Again.")).toBeInViewport();
  });
});

test.describe("a place in the Library", () => {
  test("keeps the scope of a folder through a reload, then Back", async ({ page }) => {
    const parent = await folder(page, `scope-parent-${STAMP}`);
    const child = await folder(page, `scope-child-${STAMP}`, parent.id);
    await folder(page, `scope-sibling-${STAMP}`, parent.id);
    await guide(page, "Of the folder", "x", parent.id);
    await guide(page, "Of the child", "x", child.id);
    await page.goto(`/?c=scope-parent-${STAMP}&cid=${parent.id}&v=docs`);
    const main = page.getByRole("main");
    await expect(main.getByText("Of the child")).toBeVisible();

    const scope = main.getByRole("combobox", { name: "Subfolders" });
    await scope.selectOption("here");
    await expect(main.getByText("Of the child")).toHaveCount(0);
    await page.reload();
    await expect(main.getByText("Of the folder")).toBeVisible();
    await expect(main.getByText("Of the child")).toHaveCount(0);
    await expect(scope).toHaveValue("here");

    await page.goBack();
    await expect(scope).toHaveValue("all");
    await expect(main.getByText("Of the child")).toBeVisible();
  });

  test("opens a saved view on its own folder after another took the name", async ({ page }) => {
    const name = `alfa-${STAMP}`;
    const original = await folder(page, name);
    await guide(page, "Guide of the original", "x", original.id);
    await page.goto(`/?c=${name}&cid=${original.id}&v=docs&scope=here`);
    await collapseNavigationSidebar(page);
    const view = await created(page, "saved-views", {
      name: `view-${STAMP}`,
      filters: {
        section: "documents",
        collection: name,
        collection_id: original.id,
        scope: "here",
      },
    });
    const renamed = await page.request.patch(`/api/v1/collections/${original.id}`, {
      data: { name: `beta-${STAMP}` },
    });
    expect(renamed.ok(), await renamed.text()).toBe(true);
    const impostor = await folder(page, name);
    await guide(page, "Guide of the impostor", "x", impostor.id);

    await page.goto("/");
    await page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("button", { name: "Saved views", exact: true })
      .click();
    await page
      .getByRole("complementary", { name: "Saved views", exact: true })
      .getByRole("button", { name: `view-${STAMP}` })
      .first()
      .click();

    await expect(page.getByRole("main").getByText("Guide of the original")).toBeVisible();
    await expect(page.getByText("Guide of the impostor")).toHaveCount(0);
    await expect(page).toHaveURL((url) => url.searchParams.get("cid") === String(original.id));
    await page.request.delete(`/api/v1/saved-views/${view.id}`);
  });

  test("asks which folder an old view means, then remembers the answer", async ({ page }) => {
    const tools = `tools-${STAMP}`;
    const view = await created(page, "saved-views", {
      name: `old-view-${STAMP}`,
      filters: { section: "documents", collection: `${tools}/box` },
    });
    const parent = await folder(page, tools);
    const original = await folder(page, "box", parent.id);
    await guide(page, "Guide of the first box", "x", original.id);
    const others = await folder(page, `others-${STAMP}`);
    const impostor = await folder(page, "box", others.id);
    await guide(page, "Guide of the second box", "x", impostor.id);
    for (const [id, name] of [
      [parent.id, `former-${STAMP}`],
      [others.id, tools],
    ]) {
      const renamed = await page.request.patch(`/api/v1/collections/${id}`, { data: { name } });
      expect(renamed.ok(), await renamed.text()).toBe(true);
    }
    const open = page
      .getByRole("complementary", { name: "Saved views", exact: true })
      .getByRole("button", { name: `old-view-${STAMP}` })
      .first();
    const showViews = () =>
      page
        .getByRole("navigation", { name: "Navigation", exact: true })
        .getByRole("button", { name: "Saved views", exact: true })
        .click();
    await page.goto("/");
    await showViews();
    await open.click();

    const dialog = page.getByRole("dialog", { name: "Choose where this view looks" });
    await expect(dialog).toBeVisible();
    await expect(page.getByText("Guide of the second box")).toHaveCount(0);
    await page.getByRole("textbox", { name: "Find destination", exact: true }).fill("box");
    await page.getByRole("option", { name: new RegExp(`former-${STAMP}/box`) }).click();
    await expect(page.getByRole("main").getByText("Guide of the first box")).toBeVisible();

    await page.goto("/");
    await showViews();
    await open.click();
    await expect(page.getByRole("main").getByText("Guide of the first box")).toBeVisible();
    await expect(dialog).toHaveCount(0);
    await page.request.delete(`/api/v1/saved-views/${view.id}`);
  });

  test("opens one Search view alike from both of its pickers", async ({ page }) => {
    const word = `Espátula ${STAMP}`;
    const { id } = await guide(page, word, "x");
    await expect
      .poll(
        async () => {
          const found = await page.request.get("/api/v1/search", { params: { q: word } });
          const { items }: { items: { subject_id: number }[] } = await found.json();
          return items.map((item) => item.subject_id);
        },
        { timeout: 60_000 },
      )
      .toContain(id);
    const view = await created(page, "saved-views", {
      name: `search-view-${STAMP}`,
      filters: { section: "search", q: word },
    });
    const result = page.getByRole("link", { name: word });
    const open = page.getByRole("button", { name: `search-view-${STAMP}` }).first();

    await page.goto("/");
    await page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("button", { name: "Saved views", exact: true })
      .click();
    await open.click();
    await expect(page).toHaveURL(/\/search\?/);
    await expect(result).toBeVisible();
    const fromMenu = new URL(page.url()).search;

    await page.goto("/search");
    await page
      .getByRole("region", { name: "Search options" })
      .getByRole("button", { name: /^Saved views/ })
      .click();
    await open.click();
    await expect(result).toBeVisible();
    expect(new URL(page.url()).search).toBe(fromMenu);
    await page.request.delete(`/api/v1/saved-views/${view.id}`);
  });

  test("counts unmarked revisions apart from those that need a test", async ({ page }) => {
    const { id } = await folder(page, `marks-${STAMP}`);
    const names = { unmarked: `mark-none-${STAMP}`, needs_test: `mark-test-${STAMP}` };
    for (const [status, name] of Object.entries(names)) {
      await ingestModelFixture(page, name, "gcode", { collection: `marks-${STAMP}` });
      let model = 0;
      await expect(async () => {
        const found = await (await page.request.get(`/api/v1/models?q=${name}`)).json();
        model = (found.items ?? found)[0].id;
      }).toPass();
      if (status === "unmarked") continue;
      const { files } = await (await page.request.get(`/api/v1/models/${model}`)).json();
      const marked = await page.request.patch(
        `/api/v1/models/${model}/files/${files[0].id}/revision`,
        { data: { revision_status: status } },
      );
      expect(marked.ok(), await marked.text()).toBe(true);
    }
    await page.goto(`/?c=marks-${STAMP}&cid=${id}`);
    const main = page.getByRole("main");
    const unmarked = page.getByRole("radio", { name: /^Unmarked/ });
    await expect(unmarked).toHaveText(/1/);
    await expect(page.getByRole("radio", { name: /^Needs test/ })).toHaveText(/1/);

    await unmarked.click();
    await expect(main.getByText(names.needs_test)).toHaveCount(0);
    await page.reload();

    await expect(main.getByText(names.unmarked).first()).toBeVisible();
    await expect(main.getByText(names.needs_test)).toHaveCount(0);
    await expect(unmarked).toBeChecked();
    await expect(unmarked).toHaveText(/1/);
  });

  test("finds a word however it is accented", async ({ page }) => {
    const nfd = `Calibracio\u0301n ${STAMP}`;
    await guide(page, nfd, "x");
    for (const typed of ["calibracion", "CALIBRACIÓN"]) {
      await page.goto(`/?v=docs&q=${encodeURIComponent(`${typed} ${STAMP}`)}`);
      await expect(page.getByRole("main").getByText(nfd)).toBeVisible();
      await expect(async () => {
        await page.goto(`/search?type=document&q=${encodeURIComponent(`${typed} ${STAMP}`)}`);
        await expect(page.getByRole("link", { name: nfd })).toBeVisible({ timeout: 2_000 });
      }).toPass();
    }
  });
});

test.describe("a past revision found by Search", () => {
  test("opens that revision", async ({ page }) => {
    const name = `older-revision-${STAMP}`;
    await ingestModelFixture(page, name, "gcode");
    let id = 0;
    await expect(async () => {
      const found = await (await page.request.get(`/api/v1/models?q=${name}`)).json();
      id = (found.items ?? found)[0].id;
    }).toPass();
    const model = await (await page.request.get(`/api/v1/models/${id}`)).json();
    const first = model.files[0].id;
    const label = `slowwalls${STAMP}`;
    const labelled = await page.request.patch(`/api/v1/models/${id}/files/${first}/revision`, {
      data: { revision_label: label },
    });
    expect(labelled.ok(), await labelled.text()).toBe(true);
    const added = await page.request.post(`/api/v1/models/${id}/gcode-revisions`, {
      multipart: {
        file: {
          name: "current.gcode",
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(`${name}-second`)),
        },
        is_recommended: "true",
      },
    });
    expect(added.ok(), await added.text()).toBe(true);

    await expect(async () => {
      await page.goto(`/search?q=${label}`);
      await expect(page.getByText(/Matches revision 1/)).toBeVisible({ timeout: 2_000 });
    }).toPass();
    await page.getByRole("link", { name: /Open revision 1/ }).click();

    await expect(page).toHaveURL(new RegExp(`revision=${first}`));
    await expect(page.getByRole("button", { name: /Rev 1\b/, pressed: true })).toBeVisible();
    const after = await (await page.request.get(`/api/v1/models/${id}`)).json();
    expect(after.files.find((file: { id: number }) => file.id === first).is_recommended).toBe(
      false,
    );
  });
});
