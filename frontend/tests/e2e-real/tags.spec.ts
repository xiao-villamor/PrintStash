/**
 * Deleting a tag that models are actually using.
 *
 * The confirmation step is the point. Removing a tag from the system removes it from
 * every model that carries it, which is not what "delete" looks like from a single model's
 * edit form — so the flow asks first, and this test is what keeps it asking.
 */
import { test, expect } from "./helpers";
import {
  openModelPage,
  clickModelAction,
  ingestModelFixture,
  modelCard,
  uploadModel,
} from "./util";

test.describe("tags", () => {
  test("assigns a newly created tag from the model overview", async ({ page }) => {
    const tag = `e2e-quick-tag-${Date.now()}`;
    const model = `e2e-quick-tagged-${Date.now()}`;

    await ingestModelFixture(page, model, "stl");
    await page.goto("/");
    await openModelPage(page, model);
    const addTag = page.getByRole("button", { name: `Add tags to ${model}` });
    await expect(addTag).toHaveCSS("border-top-style", "dotted");
    await addTag.press("Enter");
    const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
    const search = dialog.getByRole("combobox", { name: "Find or create tag" });
    await expect(search).toBeFocused();
    await search.fill(tag);
    await search.press("Enter");
    await expect(dialog.getByRole("status")).toHaveText("Saved");
    await search.press("Escape");
    await expect(dialog).toBeHidden();

    await page.reload();
    await expect(
      page.getByRole("region", { name: "Model details" }).getByText(tag, { exact: true }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: `Edit tags for ${model}` })).toBeVisible();
  });

  test("reviews a conflicting quick-tag draft before replacing current tags", async ({ page }) => {
    const stamp = Date.now();
    const name = `e2e-tag-conflict-${stamp}`;
    const draftTag = `draft-${stamp}`;
    const remoteTag = `remote-${stamp}`;
    await uploadModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    expect(href).toMatch(/^\/models\/\d+/);
    const id = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(Number.isSafeInteger(id)).toBe(true);
    try {
      await modelCard(page, name).click({ button: "right" });
      await page.getByRole("menuitem", { name: `Add tags to ${name}` }).click();
      const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
      await dialog.getByLabel("Find or create tag").fill(draftTag);
      await dialog.getByRole("option", { name: /Create tag/ }).click();
      const before = await (await page.request.get(`/api/v1/models/${id}`)).json();
      const competing = await page.request.patch(`/api/v1/models/${id}`, {
        headers: {
          "If-Match": `"model-${id}-e${before.edit_epoch}-v${before.edit_version}"`,
          "X-PrintStash-Edit-Contract": "conditional-v1",
        },
        data: { tags: [remoteTag] },
      });
      expect(competing.ok()).toBe(true);
      const latest = await competing.json();
      await dialog.getByRole("button", { name: "Save tags" }).click();
      await expect(dialog.getByRole("button", { name: "Save tags" })).toBeDisabled();
      await expect(dialog.getByRole("button", { name: `Remove ${draftTag}` })).toBeVisible();
      await dialog.getByRole("button", { name: "Review latest version" }).click();
      await expect(dialog.getByText(remoteTag, { exact: true })).toBeVisible();
      const savedResponse = page.waitForResponse(
        (response) =>
          response.url().endsWith("/models/batch/tags") && response.request().method() === "POST",
      );
      await dialog.getByRole("button", { name: "Save my draft against this version" }).click();
      const saved = await savedResponse;
      expect(saved.ok()).toBe(true);
      expect(saved.request().postDataJSON().expected_versions).toEqual({
        [id]: { edit_epoch: latest.edit_epoch, edit_version: latest.edit_version },
      });
      await expect(dialog).toHaveCount(0);
      const persisted = await (await page.request.get(`/api/v1/models/${id}`)).json();
      expect(persisted.tags).toEqual([draftTag]);
      expect(persisted.edit_version).toBeGreaterThan(latest.edit_version);
    } finally {
      expect((await page.request.delete(`/api/v1/models/${id}`)).ok()).toBe(true);
    }
  });

  test("delete an assigned tag from model editing (with confirm)", async ({ page }) => {
    const tag = `e2e-assigned-${Date.now()}`;
    const model = `e2e-tagged-${Date.now()}`;

    await uploadModel(page, model, { tag });
    const href = await modelCard(page, model).getAttribute("href");
    expect(href).toMatch(/^\/models\/\d+/);
    const id = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(Number.isSafeInteger(id)).toBe(true);
    await openModelPage(page, model);
    await clickModelAction(page, "Edit details");
    await page.getByRole("button", { name: `Remove ${tag}` }).click();
    await page.getByPlaceholder("Search or create — press Enter").fill(tag);
    const del = page.getByRole("button", { name: `Delete tag ${tag}` });
    await expect(del).toBeVisible();

    await del.click();
    const deleted = page.waitForResponse(
      (response) => /\/tags\/\d+$/.test(response.url()) && response.request().method() === "DELETE",
    );
    await page
      .getByRole("dialog", { name: "Delete tag?" })
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    expect((await deleted).ok()).toBe(true);
    await expect(del).toHaveCount(0);
    const persisted = await (await page.request.get(`/api/v1/models/${id}`)).json();
    expect(persisted.tags).toEqual([]);
    const catalog = await (await page.request.get("/api/v1/tags")).json();
    expect(catalog.some((item: { name: string }) => item.name === tag)).toBe(false);
  });
});
