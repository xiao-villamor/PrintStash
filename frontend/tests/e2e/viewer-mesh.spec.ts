/*
 * The 3D preview reads the compact mesh a Model read names, never the STL.
 *
 * The mesh is the encoder's own output (the fixture the Rust encoder test keeps
 * current), decoded by the WebAssembly decoder in the browser's worker. Its
 * header carries a uniform red, so red on the canvas proves that these bytes,
 * not the STL, reached the screen.
 */
import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

import { useMockApi } from "./_setup";
import type { ModelRead } from "../../src/types/models";

useMockApi();

const MESH_URL = "/api/v1/files/1/viewer-mesh?v=e2e";

async function serveCompactMesh(page: Page) {
  const mesh = await readFile(
    new URL("../../src/lib/__tests__/fixtures/tetrahedron.psvm", import.meta.url),
  );
  await page.route("**/api/v1/models/1", async (route) => {
    const response = await route.fetch();
    // SAFETY: the mock API's Model detail fixture has the complete ModelRead contract.
    const model = (await response.json()) as ModelRead;
    await route.fulfill({
      status: response.status(),
      json: {
        ...model,
        files: model.files.map((file) =>
          file.id === 1 ? { ...file, viewer_mesh_url: MESH_URL } : file,
        ),
      },
    });
  });
  await page.route("**/api/v1/files/1/viewer-mesh?*", (route) =>
    route.fulfill({ contentType: "application/vnd.printstash.viewer-mesh", body: mesh }),
  );
}

/** Pixels of the canvas that read as the mesh's red, decoded in the page. */
async function redPixels(page: Page, png: Buffer): Promise<number> {
  return page.evaluate(async (source) => {
    const image = new Image();
    image.src = `data:image/png;base64,${source}`;
    await image.decode();
    const canvas = new OffscreenCanvas(image.width, image.height);
    const context = canvas.getContext("2d");
    if (context === null) throw new Error("2d context unavailable");
    context.drawImage(image, 0, 0);
    const { data } = context.getImageData(0, 0, image.width, image.height);
    let red = 0;
    for (let index = 0; index < data.length; index += 4) {
      const [r, g, b] = [data[index], data[index + 1], data[index + 2]];
      if (r > 120 && r > 1.8 * g && r > 1.6 * b) red += 1;
    }
    return red;
  }, png.toString("base64"));
}

test.describe("compact viewer mesh", () => {
  test("renders the compact mesh without downloading the STL", async ({ page }) => {
    await serveCompactMesh(page);
    const requested: string[] = [];
    page.on("request", (request) => {
      const { pathname } = new URL(request.url());
      if (/^\/api\/v1\/files\/1\/(stl|viewer-mesh)$/.test(pathname)) requested.push(pathname);
    });

    await page.goto("/models/1");
    const preview = page.getByRole("region", { name: "Preview", exact: true });
    await expect(preview.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
    await expect(preview.getByRole("status", { name: "Loading 3D preview" })).toHaveCount(0);

    const canvas = preview.locator("canvas");
    await expect.poll(async () => redPixels(page, await canvas.screenshot())).toBeGreaterThan(500);
    expect(requested).toEqual(["/api/v1/files/1/viewer-mesh"]);
  });
});
