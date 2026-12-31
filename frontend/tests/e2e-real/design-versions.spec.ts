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
import { collapseNavigationSidebar, gcodeFor, modelCard, stlFor, uploadModel } from "./util";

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

function boxStl(name: string, [x0, y0, z0]: number[], [x1, y1, z1]: number[]): string {
  const v = [
    [x0, y0, z0],
    [x1, y0, z0],
    [x1, y1, z0],
    [x0, y1, z0],
    [x0, y0, z1],
    [x1, y0, z1],
    [x1, y1, z1],
    [x0, y1, z1],
  ];
  const faces = [
    [0, 2, 1],
    [0, 3, 2],
    [4, 5, 6],
    [4, 6, 7],
    [0, 1, 5],
    [0, 5, 4],
    [1, 2, 6],
    [1, 6, 5],
    [2, 3, 7],
    [2, 7, 6],
    [3, 0, 4],
    [3, 4, 7],
  ];
  const facets = faces.map((face) =>
    ["facet normal 0 0 0", " outer loop"]
      .concat(face.map((corner) => `  vertex ${v[corner].join(" ")}`))
      .concat([" endloop", "endfacet"])
      .join("\n"),
  );
  return [`solid ${name}`, ...facets, `endsolid ${name}`].join("\n");
}

async function newVersion(page: Page, name: string, label: string, stl = stlFor(name)) {
  await page.getByRole("button", { name: "New version", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New design version" });
  await expect(dialog).toBeVisible();
  await dialog.locator(MESH_ACCEPT).setInputFiles({
    name: `${name}.stl`,
    mimeType: "model/stl",
    buffer: Buffer.from(stl),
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
    await uploadModel(page, name, { mesh: true, gcode: true });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(modelId).toBeGreaterThan(0);
    const [v1] = await history(page, modelId);
    expect(v1).toMatchObject({ number: 1, is_active: true, gcode_count: 1 });

    await page.goto(`/models/${modelId}?tab=files`);
    await newVersion(page, `${name}-v2`, "Lighter braces");
    await expect(page).toHaveURL(/version=2/);
    await expect(page.getByRole("button", { name: "Show the active version, v1" })).toBeVisible();
    let versions = await history(page, modelId);
    const v2 = versions.find((version) => version.number === 2)!;
    expect(v2).toMatchObject({ is_active: false, gcode_count: 0, parents: [{ number: 1 }] });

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

    await page.getByRole("combobox", { name: "Design version" }).selectOption(String(v2.id));
    await page.getByRole("button", { name: "Compare v1 with v2", exact: true }).click();
    const compare = page.getByRole("region", { name: "Compare versions" });
    await expect(compare.getByRole("combobox", { name: "Reference" })).toHaveValue(String(v1.id));
    await expect(compare.getByRole("combobox", { name: "Compare" })).toHaveValue(String(v2.id));

    await compare.getByRole("button", { name: "Activate v2", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: "Activate v2?" });
    await confirm.getByRole("button", { name: "Activate v2", exact: true }).click();
    await expect(confirm).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Show the active version, v2" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("button", { name: "Show the active version, v2" })).toBeVisible();

    const active = await modelRead(page, modelId);
    expect(active.active_design_version_id).toBe(v2.id);
    versions = await history(page, modelId);
    expect(versions.find((version) => version.is_active)?.recommended_file_id).toBe(v2Gcode[0].id);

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

    await page.goto(`/models/${modelId}?tab=files`);
    await newVersion(page, wrong, "Wrong part");
    await expect(page).toHaveURL(/version=2/);

    await page.getByRole("button", { name: "Remove v2", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Remove v2?" });
    await dialog.getByRole("button", { name: "Remove v2", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).not.toHaveURL(/version=/);
    expect((await history(page, modelId)).map((version) => version.number)).toEqual([1]);

    await uploadModel(page, wrong, { mesh: true, gcode: false });
    const other = await modelCard(page, wrong).getAttribute("href");
    expect(Number(other?.match(/^\/models\/(\d+)/)?.[1])).not.toBe(modelId);
  });

  test("Compare measures what the new version added, in millimetres", async ({ page }) => {
    const name = `e2e-dv-geometry-${Date.now()}`;
    await uploadModel(page, name, {
      gcode: false,
      meshFile: {
        name: `${name}.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(boxStl(name, [0, 0, 0], [20, 10, 5])),
      },
    });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    expect(modelId).toBeGreaterThan(0);

    await page.goto(`/models/${modelId}?tab=files`);
    await newVersion(page, `${name}-v2`, "Longer", boxStl(`${name}-v2`, [0, 0, 0], [20, 14, 5]));
    await page.getByRole("button", { name: "Compare v1 with v2", exact: true }).click();
    const compare = page.getByRole("region", { name: "Compare versions" });
    await compare.getByRole("tab", { name: "Geometry changes" }).click();

    const geometry = compare.getByRole("region", { name: "Geometry changes" });
    const figure = (label: string) => geometry.locator(`dt:text-is("${label}") + dd`);
    await expect(figure("Most added")).toHaveText("+4 mm", { timeout: 60_000 });
    await expect(figure("Most removed")).toHaveText("—");
    await expect(figure("Volume")).toHaveText("1 cm³ → 1.4 cm³");
    await expect(geometry.getByRole("figure", { name: "Deviation scale" })).toBeVisible();
    await expect(geometry.locator("[data-diff-rendered]")).toHaveCount(1, { timeout: 30_000 });

    const viewer = geometry.getByLabel("Geometry comparison");
    expect(await ochrePixels(page, await viewer.screenshot())).toBeGreaterThan(100);
    await geometry.getByRole("combobox", { name: /^Tolerance/ }).selectOption("1");
    await expect(geometry.getByText("Beyond ±1 mm")).toBeVisible();
    await expect(figure("Most added")).toHaveText("+4 mm");
    await expect
      .poll(async () => ochrePixels(page, await viewer.screenshot()), { timeout: 10_000 })
      .toBeGreaterThan(100);

    await geometry.getByRole("radio", { name: "Side by side" }).click();
    await expect(geometry.getByLabel("Geometry of v1")).toBeVisible();
    await expect(geometry.getByLabel("Geometry of v2")).toBeVisible();
    await expect(geometry.locator("[data-diff-pane][data-diff-rendered]")).toHaveCount(2, {
      timeout: 30_000,
    });
    await expect(
      geometry.getByText("v1 marks the material that was removed, v2 the material that was added."),
    ).toBeVisible();

    await compare.getByRole("button", { name: "Swap versions" }).click();
    await expect(figure("Most removed")).toHaveText("−4 mm", { timeout: 60_000 });
    await expect(geometry.getByRole("combobox", { name: /^Tolerance/ })).toHaveValue("1");
    await expect(geometry.getByRole("radio", { name: "Side by side" })).toBeChecked();
  });

  test("a renamed part paired by hand stays paired after a swap", async ({ page }) => {
    const name = `e2e-dv-pair-${Date.now()}`;
    await uploadModel(page, name, {
      gcode: false,
      meshFile: {
        name: `${name}-base.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(boxStl("base", [0, 0, 0], [20, 10, 5])),
      },
    });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    await uploadModel(page, `${name}-lid`, {
      gcode: false,
      meshFile: {
        name: `${name}-lid.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(boxStl("lid", [0, 0, 0], [12, 12, 2])),
      },
    });
    const lidHref = await modelCard(page, `${name}-lid`).getAttribute("href");
    const [lid] = (await modelRead(page, Number(lidHref?.match(/^\/models\/(\d+)/)?.[1]))).files;
    const v1 = (await modelRead(page, modelId)).active_design_version_id;
    await page.route(new RegExp(`/api/v1/models/${modelId}$`), async (route) => {
      const response = await route.fetch();
      const model = await response.json();
      const files = [...model.files, { ...lid, model_id: modelId, design_version_id: v1 }];
      await route.fulfill({ response, json: { ...model, files } });
    });

    await page.goto(`/models/${modelId}?tab=files`);
    await collapseNavigationSidebar(page);
    await newVersion(page, `${name}-housing`, "Renamed", boxStl("h", [0, 0, 0], [20, 14, 5]));
    await page.getByRole("button", { name: "Compare v1 with v2", exact: true }).click();
    const compare = page.getByRole("region", { name: "Compare versions" });
    await compare.getByRole("tab", { name: "Geometry changes" }).click();
    const geometry = compare.getByRole("region", { name: "Geometry changes" });
    const figure = (label: string) => geometry.locator(`dt:text-is("${label}") + dd`);

    const part = geometry.getByRole("combobox", { name: "Part", exact: true });
    const match = geometry.getByRole("combobox", { name: "Compared with" });
    const base = part.locator("option", { hasText: "base" });
    await part.selectOption((await base.getAttribute("value"))!);
    const housing = match.locator("option", { hasText: "housing" });
    await match.selectOption((await housing.getAttribute("value"))!);
    await expect(figure("Most added")).toHaveText("+4 mm", { timeout: 60_000 });

    await compare.getByRole("button", { name: "Swap versions" }).click();
    await expect(figure("Most removed")).toHaveText("−4 mm", { timeout: 60_000 });
    await geometry.getByRole("button", { name: "Pair by name" }).click();
    await expect(figure("Most removed")).toHaveCount(0);
  });

  test("a revision that failed to upload is sent again once", async ({ page }) => {
    const name = `e2e-dv-retry-${Date.now()}`;
    await uploadModel(page, name, { mesh: true, gcode: false });
    const href = await modelCard(page, name).getAttribute("href");
    const modelId = Number(href?.match(/^\/models\/(\d+)/)?.[1]);
    await page.goto(`/models/${modelId}?tab=print`);
    await collapseNavigationSidebar(page);

    let attempts = 0;
    await page.route(`**/api/v1/models/${modelId}/gcode-revisions`, async (route) => {
      attempts += 1;
      if (attempts === 1) await route.abort("connectionreset");
      else await route.continue();
    });
    await page.getByRole("button", { name: "Add revision", exact: true }).first().click();
    const dialog = page.getByRole("dialog", { name: "Add G-code revision" });
    await dialog.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
      name: `${name}.gcode`,
      mimeType: "text/plain",
      buffer: Buffer.from(gcodeFor(name)),
    });
    await dialog.getByRole("button", { name: "Add revision" }).click();
    await dialog.getByRole("button", { name: "Retry" }).dblclick();
    await expect(dialog).toHaveCount(0, { timeout: 60_000 });
    expect(attempts).toBe(2);
    const { files } = await modelRead(page, modelId);
    expect(files.filter((file) => file.file_type === "gcode")).toHaveLength(1);
  });
});

async function ochrePixels(page: Page, png: Buffer): Promise<number> {
  return page.evaluate(
    async (source) => {
      const image = await createImageBitmap(await (await fetch(source)).blob());
      const canvas = new OffscreenCanvas(image.width, image.height);
      const context = canvas.getContext("2d")!;
      context.drawImage(image, 0, 0);
      const { data } = context.getImageData(0, 0, image.width, image.height);
      let count = 0;
      for (let at = 0; at < data.length; at += 4)
        if (data[at] > data[at + 2] * 1.4 && data[at] - data[at + 2] > 40) count += 1;
      return count;
    },
    `data:image/png;base64,${png.toString("base64")}`,
  );
}
