/**
 * Design Versions, end to end against the real backend.
 *
 * The headline promise: uploading a new design never changes what prints by
 * default. v1 keeps printing until someone explicitly activates another
 * version, each version keeps its own G-code, and the choice survives a
 * reload. Print readiness is read from the print-options API only; nothing is
 * sent to a printer.
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./helpers";
import { gcodeFor, modelCard, stlFor, uploadModel } from "./util";

const MESH_ACCEPT = 'input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf"]';

interface Version {
  id: number;
  number: number;
  is_active: boolean;
  gcode_count: number;
  recommended_file_id: number | null;
  parents: { id: number; number: number }[];
}

async function history(page: Page, modelId: number): Promise<Version[]> {
  const response = await page.request.get(`/api/v1/models/${modelId}/design-versions`);
  expect(response.ok()).toBe(true);
  return (await response.json()).items;
}

async function modelRead(page: Page, modelId: number) {
  const response = await page.request.get(`/api/v1/models/${modelId}`);
  expect(response.ok()).toBe(true);
  // SAFETY: a 200 from the model detail route is a ModelDetailRead, which
  // carries these fields; the assertion above refuses any other response.
  return response.json() as Promise<{
    active_design_version_id: number;
    files: { id: number; file_type: string; design_version_id: number; is_recommended: boolean }[];
  }>;
}

async function newVersion(page: Page, name: string, label: string) {
  await page.getByRole("button", { name: "New version", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New design version" });
  await expect(dialog).toBeVisible();
  await dialog.locator(MESH_ACCEPT).setInputFiles({
    name: `${name}.stl`,
    mimeType: "model/stl",
    buffer: Buffer.from(stlFor(name)),
  });
  await expect(dialog.getByRole("button", { name: "Create version" })).toBeEnabled();
  await dialog.getByRole("textbox", { name: /Version name/ }).fill(label);
  await dialog.getByRole("button", { name: "Create version" }).click();
  await expect(dialog).toHaveCount(0, { timeout: 60_000 });
}

async function activate(page: Page, tag: string) {
  await page.getByRole("button", { name: `Activate ${tag}`, exact: true }).click();
  const dialog = page.getByRole("dialog", { name: `Activate ${tag}?` });
  await dialog.getByRole("button", { name: `Activate ${tag}`, exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("button", { name: `Show the active version, ${tag}` })).toBeVisible();
}

test.describe("design versions", () => {
  test("new versions stay inactive until one is explicitly activated", async ({ page }) => {
    const name = `e2e-dv-${Date.now()}`;
    // v1: geometry with a recommended G-code Revision.
    await uploadModel(page, name, { mesh: true, gcode: true });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(modelId).toBeGreaterThan(0);
    const [v1] = await history(page, modelId);
    expect(v1).toMatchObject({ number: 1, is_active: true, gcode_count: 1 });

    // v2 from new geometry; v1 stays active.
    await page.goto(`/models/${modelId}?tab=files`);
    await newVersion(page, `${name}-v2`, "Lighter braces");
    await expect(page).toHaveURL(/version=2/);
    await expect(page.getByRole("button", { name: "Show the active version, v1" })).toBeVisible();
    let versions = await history(page, modelId);
    const v2 = versions.find((version) => version.number === 2)!;
    expect(v2).toMatchObject({ is_active: false, gcode_count: 0, parents: [{ number: 1 }] });

    // A G-code Revision on v2 joins v2, not v1.
    await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
    await expect(page.getByRole("heading", { name: "v2 · Lighter braces" })).toBeVisible();
    await page.getByRole("button", { name: "Add revision", exact: true }).first().click();
    const revision = page.getByRole("dialog", { name: "Add G-code revision" });
    await revision.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
      name: `${name}-v2.gcode`,
      mimeType: "text/plain",
      buffer: Buffer.from(gcodeFor(`${name}-v2`)),
    });
    await revision.getByRole("button", { name: "Add revision", exact: true }).click();
    await expect(revision).toHaveCount(0);
    const afterGcode = await modelRead(page, modelId);
    const v2Gcode = afterGcode.files.filter(
      (file) => file.file_type === "gcode" && file.design_version_id === v2.id,
    );
    expect(v2Gcode).toHaveLength(1);
    expect(v2Gcode[0].is_recommended).toBe(true);
    expect(afterGcode.active_design_version_id).toBe(v1.id);

    // A branch from v1.
    await page.getByRole("combobox", { name: "Design version" }).selectOption(String(v1.id));
    await page.getByRole("tab", { name: /^Files(?: \d+)?$/ }).click();
    await newVersion(page, `${name}-v3`, "Wider opening");
    versions = await history(page, modelId);
    expect(versions.find((version) => version.number === 3)?.parents).toEqual([
      { id: v1.id, number: 1 },
    ]);
    await expect(
      page.getByRole("list", { name: "Design history" }).getByRole("button"),
    ).toHaveCount(3);

    // Compare v1 with v2 side by side.
    await page.getByRole("combobox", { name: "Design version" }).selectOption(String(v2.id));
    await page.getByRole("button", { name: "Compare", exact: true }).click();
    const compare = page.getByRole("region", { name: "Compare versions" });
    await expect(compare.getByRole("combobox", { name: "Reference" })).toHaveValue(String(v1.id));
    await expect(compare.getByRole("combobox", { name: "Compare" })).toHaveValue(String(v2.id));

    // Activate v2 from the comparison; the choice survives a reload.
    await compare.getByRole("button", { name: "Activate v2", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: "Activate v2?" });
    await confirm.getByRole("button", { name: "Activate v2", exact: true }).click();
    await expect(confirm).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Show the active version, v2" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("button", { name: "Show the active version, v2" })).toBeVisible();

    // Quick print now resolves v2's recommended G-code; v1's is untouched.
    const active = await modelRead(page, modelId);
    expect(active.active_design_version_id).toBe(v2.id);
    versions = await history(page, modelId);
    expect(versions.find((version) => version.is_active)?.recommended_file_id).toBe(v2Gcode[0].id);

    // Reactivate v1 explicitly.
    await page.goto(`/models/${modelId}?tab=files&version=1`);
    await activate(page, "v1");
    expect((await modelRead(page, modelId)).active_design_version_id).toBe(v1.id);
  });

  test("a version added by mistake can be taken back, freeing its file", async ({ page }) => {
    const name = `e2e-dv-undo-${Date.now()}`;
    const wrong = `${name}-other`;
    await uploadModel(page, name, { mesh: true, gcode: false });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(modelId).toBeGreaterThan(0);

    // Another part's geometry uploaded as v2 of this Model by mistake.
    await page.goto(`/models/${modelId}?tab=files`);
    await newVersion(page, wrong, "Wrong part");
    await expect(page).toHaveURL(/version=2/);

    await page.getByRole("button", { name: "Remove v2", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Remove v2?" });
    await dialog.getByRole("button", { name: "Remove v2", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).not.toHaveURL(/version=/);
    expect((await history(page, modelId)).map((version) => version.number)).toEqual([1]);

    // The released file now founds the Model it belongs to.
    await uploadModel(page, wrong, { mesh: true, gcode: false });
    const other = await modelCard(page, wrong).getAttribute("href");
    expect(Number(other?.match(/^\/models\/(\d+)/)?.[1])).not.toBe(modelId);
  });
});
