/**
 * A multi-plate slicer project shows one plate at a time, as the slicer lays it out.
 *
 * The plates are derived in the background after the upload; the model page
 * then offers each plate by the slicer's number and name, and choosing one
 * shows only that plate's parts in the 3D view. A project whose build disagrees
 * with its plates still shows the slicer's previews, and says how to fix it.
 */
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import type { Page } from "@playwright/test";
import { test, expect } from "./helpers";

/** Upload one two-plate project, built with `arguments_`, and return its Model. */
async function uploadProject(page: Page, name: string, arguments_ = ""): Promise<number> {
  const backend = resolve("../backend");
  const project = execFileSync(
    resolve(backend, ".venv/bin/python"),
    [
      "-c",
      `import sys; from tests.fixtures.three_mf_projects import build_multi_plate_project; sys.stdout.buffer.write(build_multi_plate_project(marker=sys.argv[1]${arguments_}))`,
      name,
    ],
    { cwd: backend },
  );
  const upload = await page.request.post("/api/v1/ingest/model", {
    multipart: {
      file: { name: `${name}.3mf`, mimeType: "model/3mf", buffer: project },
      model_name: name,
    },
  });
  expect(upload.status()).toBe(202);
  const jobId = (await upload.json()).job_id;
  let modelId = 0;
  await expect
    .poll(
      async () => {
        const job = await (await page.request.get(`/api/v1/jobs/${jobId}`)).json();
        modelId = job.model_id;
        return job.state;
      },
      { timeout: 60_000 },
    )
    .toBe("completed");
  return modelId;
}

test.describe("3MF plates", () => {
  test("shows one plate of a multi-plate project", async ({ page }) => {
    const name = `e2e-plates-${Date.now()}`;
    const modelId = await uploadProject(page, name);
    try {
      await page.goto(`/models/${modelId}`);
      const plates = page.getByRole("group", { name: "Plates" });
      await expect(plates).toBeVisible({ timeout: 60_000 });
      await expect(page.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled({
        timeout: 60_000,
      });
      await expect(page.getByText(/^[\d.]+×[\d.]+×[\d.]+ mm$/)).toBeVisible({ timeout: 60_000 });

      await plates.getByRole("button", { name: /Plate 02.*Wall mount/ }).click();

      await expect(plates.getByRole("button", { name: /Plate 02/ })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await expect(page.getByText(/Selected plate mesh bounds/)).toBeVisible();
      await expect(page.locator("canvas")).toBeVisible();
      await expect(page.getByText("Nothing is placed on this plate")).toHaveCount(0);
      // The Model's dimensions measure the whole build, not the plate on screen.
      await expect(page.getByText(/Whole source geometry/)).toHaveCount(0);
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
    }
  });

  test("shows a plate whose object stands away from its own origin", async ({ page }) => {
    const modelId = await uploadProject(
      page,
      `e2e-plates-origin-${Date.now()}`,
      ", placements=((128.0, 128.0), (128.0, 128.0)), cube_offsets=((0, 0), (307.2, 0))",
    );
    try {
      await page.goto(`/models/${modelId}`);

      await page
        .getByRole("group", { name: "Plates" })
        .getByRole("button", { name: /Plate 02.*Wall mount/ })
        .click({ timeout: 60_000 });

      await expect(page.getByText(/Selected plate mesh bounds/)).toBeVisible({ timeout: 60_000 });
      await expect(page.getByText("Nothing is placed on this plate")).toHaveCount(0);
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
    }
  });

  test("shows only the slicer's previews when the build disagrees", async ({ page }) => {
    const modelId = await uploadProject(
      page,
      `e2e-plates-unplaced-${Date.now()}`,
      ", placements=((128.0, 128.0), (128.0, 128.0))",
    );
    try {
      await page.goto(`/models/${modelId}`);

      const previews = page.getByRole("region", { name: /Slicer previews, not verified/ });
      await expect(previews.locator("img")).toHaveCount(2, { timeout: 60_000 });
      await expect(previews.getByText(/Check the arrangement in your slicer/)).toBeVisible();
      await expect(page.getByRole("group", { name: "Plates" })).toHaveCount(0);
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
    }
  });
});
