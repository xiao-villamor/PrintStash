/** A filtered collection must survive both the Model's Back link and a fresh Library load. */
import { randomUUID } from "node:crypto";
import { expect, test } from "./helpers";
import { settleLibraryRead } from "../e2e/_library";
import {
  collapseNavigationSidebar,
  ingestModelFixture,
  modelCard,
  openFilters,
  openModelPage,
  revealCollectionCard,
} from "./util";

test.describe("Library navigation", () => {
  test("restores a filtered collection after Model detail navigation", async ({ page }) => {
    const collection = `parts${randomUUID().slice(0, 8)}`;
    const gcode = `${collection}-print`;
    const mesh = `${collection}-mesh`;
    const outside = `${collection}-outside`;
    const created = await page.request.post("/api/v1/collections", { data: { name: collection } });
    expect(created.status()).toBe(201);
    const { id }: { id: number } = await created.json();
    const modelIds: number[] = [];
    // The search index may lag ingestion. Use the completed Job's identity for cleanup.
    const seed = async (name: string, type: "gcode" | "stl", folder?: string) => {
      const job = await ingestModelFixture(page, name, type, { collection: folder });
      const response = await page.request.get(`/api/v1/jobs/${job.job_id}`);
      expect(response.ok()).toBe(true);
      const { model_id }: { model_id: number | null } = await response.json();
      if (!model_id) throw new Error("Missing Library fixture data");
      modelIds.push(model_id);
      return model_id;
    };
    const heading = page.getByRole("heading", { name: collection, exact: true });
    const inCollection = (url: URL) =>
      url.pathname === "/" &&
      url.searchParams.get("c") === collection &&
      url.searchParams.get("cid") === String(id);
    const filters = page.getByRole("dialog", { name: "Filter Models", exact: true });
    const fileType = filters.getByRole("button", { name: "File type", exact: true });
    const checkbox = filters.getByRole("checkbox", { name: "G-code", exact: true });
    const expectFiltered = async () => {
      await expect(heading).toBeVisible();
      await expect(page.getByText("File type: G-code", { exact: true })).toBeVisible();
      await settleLibraryRead(page, modelCard(page, gcode));
      await expect(page.getByRole("main")).toHaveAttribute("aria-busy", "false");
      await expect(modelCard(page, mesh)).toHaveCount(0);
      await expect(modelCard(page, outside)).toHaveCount(0);
    };

    try {
      const target = await test.step("seed Library", async () => {
        const modelId = await seed(gcode, "gcode", collection);
        await seed(mesh, "stl", collection);
        await seed(outside, "gcode");
        return modelId;
      });
      await test.step("select collection", async () => {
        await page.goto("/");
        await collapseNavigationSidebar(page);
        await settleLibraryRead(page, modelCard(page, outside));
        await (await revealCollectionCard(page, collection)).click();
        await expect(page).toHaveURL(inCollection);
        await expect(heading).toBeVisible();
        await settleLibraryRead(page, modelCard(page, gcode));
        await expect(modelCard(page, mesh), "Missing Library fixture data: STL card").toBeVisible();
        await expect(modelCard(page, outside)).toHaveCount(0);
      });
      await test.step("filter by G-code", async () => {
        await openFilters(page);
        await fileType.click();
        await checkbox.check();
        await page.keyboard.press("Escape");
        await expect(page).toHaveURL(
          (url) => inCollection(url) && url.searchParams.getAll("file_type").join() === "gcode",
        );
        await expectFiltered();
      });
      const origin = new URL(page.url());
      await test.step("open Model", async () => {
        await openModelPage(page, gcode);
        await expect(page).toHaveURL(
          (url) =>
            url.pathname === `/models/${target}` &&
            url.searchParams.get("return") === origin.pathname + origin.search,
        );
        await expect(page.getByRole("heading", { name: gcode, exact: true })).toBeVisible();
      });
      await test.step("return to filtered collection", async () => {
        await page.getByRole("link", { name: "Back", exact: true }).click();
        await expect(page).toHaveURL(origin.href);
        await expectFiltered();
      });
      await test.step("reload filtered collection", async () => {
        await page.reload();
        await expect(page).toHaveURL(origin.href);
        await collapseNavigationSidebar(page);
        await expectFiltered();
      });
    } finally {
      await test.step("remove fixtures", async () => {
        for (const modelId of modelIds) {
          expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBe(true);
          expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBe(true);
        }
        expect((await page.request.delete(`/api/v1/collections/${id}`)).ok()).toBe(true);
        expect((await page.request.delete(`/api/v1/collections/${id}/purge`)).ok()).toBe(true);
      });
    }
  });
});
