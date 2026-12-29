/**
 * The model page: its history, its tags, and getting its files back out.
 *
 * The tag editor is the interesting one — Cancel must discard and Save must persist, and
 * a form that saves on Cancel silently rewrites somebody's library. The download test is
 * here because it goes through the browser's own save machinery, which nothing below this
 * tier can exercise. Heading quick rename must reach the same persistent editor and
 * keep cancelled name drafts out of the saved Model.
 */
import type { DerivativeRead, ModelRead } from "../../src/types";
import { test, expect } from "./helpers";
import {
  clickModelAction,
  collapseNavigationSidebar,
  gcodeFor,
  modelCard,
  openModelPage,
  uploadGcodeModel,
  uploadModel,
} from "./util";

test.describe("model detail", () => {
  test("persists a Markdown description", async ({ page }) => {
    const name = `e2e-markdown-${Date.now()}`;
    await uploadGcodeModel(page, name);
    await openModelPage(page, name);
    await collapseNavigationSidebar(page);
    const modelId = new URL(page.url()).pathname.split("/").at(-1);
    const details = page.getByRole("region", { name: "Model details", exact: true });
    await details.getByRole("button", { name: "Add description", exact: true }).press("Enter");
    const description =
      "## Assembly instructions\n\n- Fit **both** clips.\n- Check [the source](https://www.printables.com/).\n\n| Part | Count |\n| --- | --- |\n| Clip | 2 |";
    const editor = page.getByRole("dialog", { name: "Add description" });
    const input = editor.getByRole("textbox", { name: "Description", exact: true });
    await expect(input).toBeFocused();
    await expect(editor.getByRole("textbox", { name: "Name", exact: true })).toHaveCount(0);
    await input.fill(description);
    await editor.getByRole("tab", { name: "Write", exact: true }).press("ArrowRight");
    const preview = editor.getByRole("tabpanel", { name: "Preview", exact: true });
    await expect(preview.getByRole("heading", { name: "Assembly instructions" })).toBeVisible();
    await expect(preview.getByRole("table")).toBeVisible();
    await editor.getByRole("tab", { name: "Write", exact: true }).click();
    await expect(input).toHaveValue(description);
    await editor.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect(editor).toBeHidden();
    await page.reload();
    await expect(page.getByRole("heading", { name: "Assembly instructions" })).toBeVisible();
    await expect(page.getByRole("table").getByRole("cell", { name: "Clip" })).toBeVisible();
    await expect(page.getByRole("link", { name: "the source", exact: true })).toHaveAttribute(
      "href",
      "https://www.printables.com/",
    );
    const saved = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
    expect(saved).toMatchObject({ name, description });
    expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
  });

  test("records the results of a stopped and a failed print without adding others", async ({
    page,
  }) => {
    const name = `e2e-record-result-${Date.now()}`;
    await uploadGcodeModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    const modelPath = `/api/v1${href?.split("?")[0]}`;
    const { files }: ModelRead = await (await page.request.get(modelPath)).json();
    const ran = [
      { printer_name: "Garage Voron", state: "cancelled", started_at: "2026-03-01T10:00:00Z" },
      { printer_name: "Workshop MK4", state: "completed", started_at: "2026-03-02T10:00:00Z" },
      { printer_name: "Attic Ender", state: "failed", started_at: "2026-03-03T10:00:00Z" },
    ];
    for (const print of ran) {
      const recorded = await page.request.post(`${modelPath}/print-jobs`, {
        data: { file_id: files[0].id, ...print },
      });
      expect(recorded.ok(), await recorded.text()).toBe(true);
    }
    await openModelPage(page, name);
    await collapseNavigationSidebar(page);

    await page.getByRole("button", { name: "Record result", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Record result" });
    const prints = dialog.getByRole("group", { name: "Which print was it?" });
    await expect(prints.getByRole("radio")).toHaveCount(4);
    await prints.getByRole("radio", { name: /Garage Voron/ }).check();
    await expect(dialog.getByRole("radio", { name: "Failed", exact: true })).toBeChecked();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog).toBeHidden();
    await page.getByRole("button", { name: "Record result", exact: true }).click();
    await prints.getByRole("radio", { name: /Attic Ender/ }).check();
    await dialog.getByRole("radio", { name: "Success", exact: true }).check();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog).toBeHidden();

    await page.reload();
    await page.getByRole("tab", { name: /^Activity/ }).click();
    const rows = page.getByRole("article");
    await expect(rows).toHaveCount(3);
    const stopped = rows.filter({ hasText: "Garage Voron" });
    await expect(stopped.getByText("Cancelled", { exact: true })).toBeVisible();
    await expect(stopped.getByRole("button", { name: /Came out badly/ })).toBeVisible();
    const failed = rows.filter({ hasText: "Attic Ender" });
    await expect(failed.getByText("Failed", { exact: true })).toBeVisible();
    await expect(failed.getByRole("button", { name: /Came out well/ })).toBeVisible();
    expect(
      await (
        await page.request.get(`${modelPath}/artifact-outcomes?file_id=${files[0].id}`)
      ).json(),
    ).toMatchObject([{ completed_count: 2, failed_count: 1, cancelled_count: 0 }]);
    expect((await page.request.delete(modelPath)).status()).toBe(204);
  });

  test("reads a Model's detail once when opening it", async ({ page }) => {
    const name = `e2e-single-read-${Date.now()}`;
    await uploadGcodeModel(page, name);
    const href = await modelCard(page, name).getAttribute("href");
    const id = href?.match(/\/models\/(\d+)/)?.[1];
    if (!id) throw new Error("Missing Model card destination");
    const detailApi = `/api/v1/models/${id}`;
    const modelResponse = await page.request.get(detailApi);
    expect(modelResponse.ok()).toBe(true);
    const { files }: ModelRead = await modelResponse.json();
    expect(files).toHaveLength(1);
    // Derivatives can refresh the detail independently of the subscription. Wait
    // for this Artifact's recipes to settle, including background jobs without an owner.
    await expect
      .poll(async () => {
        const response = await page.request.get(`/api/v1/files/${files[0].id}/derivatives`);
        expect(response.ok()).toBe(true);
        const derivatives: DerivativeRead[] = await response.json();
        return derivatives.map(({ kind, state }) => ({ kind, state }));
      })
      .toEqual(
        expect.arrayContaining([
          { kind: "metadata", state: "ready" },
          { kind: "thumbnail", state: expect.stringMatching(/^(ready|skipped)$/) },
        ]),
      );
    const acknowledged: string[] = [];
    page.on("websocket", (socket) =>
      socket.on("framereceived", (frame) => {
        const notice: { type?: string; channel?: string } = JSON.parse(String(frame.payload));
        if (notice.type === "subscribed" && notice.channel) acknowledged.push(notice.channel);
      }),
    );
    // Include a read warmed by pointer intent as the Library first renders.
    const reads: string[] = [];
    page.on("response", (response) => {
      if (response.ok() && response.request().method() === "GET") {
        reads.push(new URL(response.url()).pathname);
      }
    });
    await page.goto("/");
    const card = modelCard(page, name);
    await expect(card).toBeVisible();
    await page.waitForLoadState("networkidle");
    await card.click();
    await expect(
      page.locator("#model-drawer").getByRole("heading", { name, exact: true }),
    ).toBeVisible();
    // The acknowledgement is what used to trigger a second read; wait for it, then for quiet.
    await expect.poll(() => acknowledged).toContain(`model:${id}`);
    await expect.poll(() => reads).toContain(detailApi);
    await page.waitForLoadState("networkidle");

    expect(reads.filter((path) => path === detailApi)).toHaveLength(1);
    expect((await page.request.delete(detailApi)).status()).toBe(204);
  });

  test("warms a Model's detail while the pointer rests on its card", async ({ page }) => {
    const name = `e2e-open-intent-${Date.now()}`;
    // G-code cards already read detail to render revisions.
    await uploadModel(page, name, { mesh: true, gcode: false });
    const reads: string[] = [];
    page.on("request", (request) => reads.push(new URL(request.url()).pathname));
    await page.goto("/");
    const card = modelCard(page, name);
    await expect(card).toBeVisible();
    await page.waitForLoadState("networkidle");
    const href = await card.getAttribute("href");
    const id = href?.match(/\/models\/(\d+)/)?.[1];
    if (!id) throw new Error("Missing Model card destination");
    const detailApi = `/api/v1/models/${id}`;
    expect(reads).not.toContain(detailApi);

    const warmed = page.waitForResponse(
      (response) => new URL(response.url()).pathname === detailApi,
    );
    await card.hover();

    expect((await warmed).status()).toBe(200);
    await expect(page).toHaveURL(/\/(\?.*)?$/);
    expect((await page.request.delete(`/api/v1/models/${id}`)).status()).toBe(204);
  });

  test("quick-renames a Model from its detail heading", async ({ page }) => {
    const name = `e2e-quick-rename-${Date.now()}`;
    const renamed = `${name}-renamed`;
    await uploadGcodeModel(page, name);
    await openModelPage(page, name);

    // ── Double-click the heading and persist the new name ──
    await page.getByRole("heading", { name, exact: true }).dblclick();
    const input = page.getByRole("textbox", { name: "Model name", exact: true });
    await expect(input).toBeFocused();
    await expect(input).toHaveValue(name);
    await input.fill(renamed);
    await input.press("Enter");
    await expect(page.getByRole("heading", { name: renamed, exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: renamed, exact: true })).toBeVisible();

    // ── Use the pen with the keyboard, then discard the draft ──
    const renameButton = page.getByRole("button", {
      name: `Rename ${renamed}`,
      exact: true,
    });
    await renameButton.focus();
    await renameButton.press("Enter");
    await expect(input).toBeFocused();
    await input.fill(`${renamed}-discarded`);
    await input.press("Escape");
    await expect(input).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("heading", { name: renamed, exact: true })).toBeVisible();

    // ── Remove the Model and its Artifacts from the shared test database ──
    await clickModelAction(page, "Delete model");
    await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
    await page.goto("/settings?section=trash");
    await page
      .getByRole("checkbox", { name: `Select deleted model ${renamed}`, exact: true })
      .locator("..")
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await page.getByRole("button", { name: "Delete forever", exact: true }).click();
    await expect(page.getByText(renamed, { exact: true })).toHaveCount(0);
  });

  test("reopens a saved result from the Activity receipt", async ({ page }) => {
    const name = `e2e-hist-${Date.now()}`;
    const printerName = `E2E Rig ${Date.now()}`;
    const upload = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `${name}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(name)),
        },
        model_name: name,
      },
    });
    expect(upload.status()).toBe(202);
    const jobPath = `/api/v1/jobs/${(await upload.json()).job_id}`;
    await expect
      .poll(async () => (await (await page.request.get(jobPath)).json()).state)
      .toBe("completed");
    const { model_id: modelId } = await (await page.request.get(jobPath)).json();
    expect(modelId).toBeTruthy();
    await page.goto(`/models/${modelId}`);
    await collapseNavigationSidebar(page);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await page.getByRole("button", { name: "Record result", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Record result" });

    await expect(dialog.getByText("Choose the printer that ran it.")).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Save record" })).toBeDisabled();
    await expect(dialog.getByRole("radio", { name: "Success", exact: true })).toBeChecked();
    await dialog.getByRole("button", { name: "Printer", exact: true }).click();
    await page.getByRole("button", { name: "Other (not listed)…", exact: true }).click();
    await dialog.getByRole("textbox", { name: "Printer name" }).fill(printerName);

    await dialog.getByRole("button", { name: "Save record", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "View activity ›" }).click();
    await expect(page.getByRole("heading", { name: "Print history" })).toBeVisible();
    await page.reload();
    await expect(page.getByText(printerName, { exact: false })).toBeVisible();
    expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
  });

  test("edit a model's tags: Cancel discards, Save persists", async ({ page }) => {
    const stamp = Date.now();
    const name = `e2e-edit-${stamp}`;
    const dropTag = `e2e-drop-${stamp}`;
    const keepTag = `e2e-keep-${stamp}`;
    await uploadGcodeModel(page, name);

    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();

    const tagInput = page.getByPlaceholder("Search or create — press Enter");
    const details = page.getByRole("dialog", { name: "Edit Model details" });
    const tags = page.getByTestId("model-detail-sidebar");

    // Cancel discards: inline-create a tag in edit mode, then cancel.
    await clickModelAction(page, "Edit details");
    await tagInput.fill(dropTag);
    await tagInput.press("Enter");
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(tags.getByText(dropTag, { exact: true })).toHaveCount(0);

    // Save persists: inline-create a different tag and save — it shows as a chip.
    await clickModelAction(page, "Edit details");
    await tagInput.fill(keepTag);
    await tagInput.press("Enter");
    await details.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect(details).toBeHidden();
    await expect(tags.getByText(keepTag, { exact: true })).toBeVisible();
    await page.reload();
    await expect(tags.getByText(keepTag, { exact: true })).toBeVisible();
  });

  test("download a G-code revision", async ({ page }) => {
    const name = `e2e-dl-${Date.now()}`;
    await uploadGcodeModel(page, name);

    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await page.getByRole("tab", { name: "Print" }).click();
    const print = page.getByTestId("model-detail-sidebar");
    await print.getByRole("button", { name: "Revisions", exact: true }).click();
    await print.getByRole("button", { name: "More actions for Rev 1", exact: true }).click();

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("menuitem", { name: "Download G-code", exact: true }).click(),
    ]);
    expect(download.suggestedFilename()).toBe(`${name}.gcode`);
  });
});
