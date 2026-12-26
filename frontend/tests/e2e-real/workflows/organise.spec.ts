/** Where a Model is and how it is labelled survive the Trash. */
import {
  clickModelAction,
  createCollectionViaVault,
  modelCard,
  openModelPage,
  uploadGcodeModel,
} from "../util";
import { expect, test } from "./workflow";

test.describe("organise", () => {
  test("survives the Trash", async ({ workflow }) => {
    const name = `part-${workflow.run}`;
    const collection = `shelf-${workflow.run}`;
    const tag = `spare-${workflow.run}`;
    const page = await workflow.signIn(workflow.admin);
    await page.getByRole("button", { name: "Toggle sidebar", exact: true }).click();
    await workflow.step(page, "Create a collection", () =>
      createCollectionViaVault(page, collection),
    );
    await workflow.step(page, "Upload a Model at the root", () => uploadGcodeModel(page, name));

    await workflow.step(page, "Tag the Model", async () => {
      await openModelPage(page, name);
      await page.getByRole("button", { name: `Add tags to ${name}` }).click();
      const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
      const search = dialog.getByRole("combobox", { name: "Find or create tag" });
      await search.fill(tag);
      await search.press("Enter");
      await expect(dialog.getByRole("status")).toHaveText("Saved");
      await search.press("Escape");
      await expect(dialog).toBeHidden();
    });
    const id = Number(new URL(page.url()).pathname.split("/").at(-1));
    const read = async () => {
      const model = await workflow.read(page, `models/${id}`);
      return { collection: model.collection, tags: model.tags };
    };

    await workflow.step(page, "Move the Model to the collection", async () => {
      await page.goto("/?type=all");
      await modelCard(page, name).hover();
      await page.getByRole("checkbox", { name: `Select ${name}`, exact: true }).click();
      await page.getByRole("button", { name: "Move", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: /^Move \d+ item/ });
      await dialog.getByPlaceholder("Find destination").fill(collection);
      await dialog.getByRole("option", { name: new RegExp(`^${collection} `) }).click();
      await dialog.getByRole("button", { name: "Move here" }).click();
      await expect(dialog).toBeHidden();
      await page.goto(`/?c=${collection}`);
      await expect(modelCard(page, name)).toBeVisible();
    });
    const organised = await read();
    workflow.fact("model after the move", organised);
    expect(organised.tags).toEqual([tag]);

    await workflow.step(page, "Move the Model to the Trash", async () => {
      await openModelPage(page, name);
      await clickModelAction(page, "Delete model");
      await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
      await page.goto(`/?c=${collection}`);
      await expect(page.getByRole("heading", { name: collection, exact: true })).toBeVisible();
      await expect(modelCard(page, name)).toHaveCount(0);
    });

    await workflow.step(page, "Restore the Model from the Trash", async () => {
      await page.goto("/settings?section=trash");
      const chosen = page.getByRole("checkbox", {
        name: `Select deleted model ${name}`,
        exact: true,
      });
      await chosen.locator("..").getByRole("button", { name: "Restore", exact: true }).click();
      await expect(chosen).toHaveCount(0);
    });
    const restored = await read();
    workflow.fact("model after the restore", restored);
    await workflow.step(page, "See it where it was", async () => {
      await page.goto(`/?c=${collection}`);
      await expect(modelCard(page, name)).toBeVisible();
    });
    expect(restored).toEqual(organised);
  });
});
