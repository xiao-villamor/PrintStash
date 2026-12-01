/** Real ingestion publishes a complete, browsable view set without geometry transfer. */
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import type { Page } from "@playwright/test";
import { test, expect } from "./helpers";
import type { DerivativeRead, JobAccepted, JobStatus, ModelRead } from "../../src/types";

function previewMode(page: Page, name: string) {
  return page
    .getByRole("radiogroup", { name: "Multi-angle previews", exact: true })
    .getByRole("radio", { name, exact: true });
}

test.describe("Generated Model views", () => {
  test("browses every generated flat-model view from its card", async ({ page }, testInfo) => {
    test.setTimeout(240_000);
    await page.goto("/settings?section=previews");
    const mode = previewMode(page, "Angle views");
    await expect(mode).toBeEnabled();
    await mode.click();
    await expect(mode).toBeChecked();
    await expect(mode).toBeEnabled();
    await page.setViewportSize({ width: 2560, height: 1440 });
    const name = `e2e-flat-tray-${Date.now()}`;
    const backend = resolve("../backend");
    const mesh = execFileSync(
      resolve(backend, ".venv/bin/python"),
      [
        "-c",
        "import sys,trimesh; m=trimesh.creation.box(extents=(100,120,float(sys.argv[1]))); sys.stdout.buffer.write(m.export(file_type='stl'))",
        String(1 + (Date.now() % 1_000_000) / 1_000_000),
      ],
      { cwd: backend },
    );
    const upload = await page.request.post("/api/v1/ingest/model", {
      multipart: {
        file: { name: `${name}.stl`, mimeType: "model/stl", buffer: mesh },
        model_name: name,
      },
    });
    expect(upload.status(), await upload.text()).toBe(202);
    const jobId: string = (await upload.json()).job_id;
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
    try {
      await expect
        .poll(
          async () => {
            const model: ModelRead = await (
              await page.request.get(`/api/v1/models/${modelId}`)
            ).json();
            return model.previews.kind === "artifact" ? model.previews.published?.profile : null;
          },
          { timeout: 180_000 },
        )
        .toBe("orbit");
      await page.goto(`/?q=${name}`);
      const card = page.locator("main article").filter({
        has: page.locator(`[data-model-preview="${name}"]`),
      });
      await expect(card.locator("img")).toHaveAttribute("data-preview-view", "cover");
      await card.hover();
      for (const id of ["orbit-0", "orbit-1", "orbit-2", "orbit-3", "face", "cover"]) {
        await card.getByRole("button", { name: "Next preview", exact: true }).click();
        await expect(card.locator("img")).toHaveAttribute("data-preview-view", id);
      }
      await card.getByRole("button", { name: "Previous preview", exact: true }).click();
      await expect(card.locator("img")).toHaveAttribute("data-preview-view", "face");
      await page.screenshot({ path: testInfo.outputPath("flat-card-2k.png") });
      await card.getByRole("button", { name: "Model views", exact: true }).click();
      const gallery = page.getByRole("dialog", { name: "Model views" });
      await gallery.getByRole("button", { name: "Back right", exact: true }).click();
      await expect(gallery.locator("img[data-preview-view]")).toHaveAttribute(
        "data-preview-view",
        "orbit-2",
      );
      await page.screenshot({ path: testInfo.outputPath("flat-gallery-2k.png") });
      await page.setViewportSize({ width: 390, height: 844 });
      await gallery.getByRole("button", { name: "Front right", exact: true }).click();
      await expect(gallery.locator("img[data-preview-view]")).toHaveAttribute(
        "data-preview-view",
        "orbit-1",
      );
      await expect(gallery.getByRole("button", { name: "Close", exact: true })).toBeInViewport();
      await page.screenshot({ path: testInfo.outputPath("flat-gallery-mobile.png") });
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
      await page.request.put("/api/v1/config", {
        data: { derivatives_previews_enabled: false, derivatives_previews_include_poles: false },
      });
    }
  });

  test("controls multi-angle generation without delaying ordinary covers", async ({
    page,
  }, testInfo) => {
    test.setTimeout(240_000);
    await page.goto("/settings?section=previews");
    const single = previewMode(page, "One thumbnail");
    const angles = previewMode(page, "Angle views");
    const poles = previewMode(page, "Angle views + top and bottom");
    await single.click();
    await expect(single).toBeEnabled();
    await page.reload();
    await expect(single).toBeChecked();
    const name = `e2e-multi-angle-${Date.now()}`;
    const backend = resolve("../backend");
    const mesh = execFileSync(
      resolve(backend, ".venv/bin/python"),
      [
        "-c",
        "import sys,trimesh; m=trimesh.creation.box(extents=(10,12,float(sys.argv[1]))); sys.stdout.buffer.write(m.export(file_type='stl'))",
        String(14 + (Date.now() % 1_000_000) / 1_000_000),
      ],
      { cwd: backend },
    );
    const upload = await page.request.post("/api/v1/ingest/model", {
      multipart: {
        file: { name: `${name}.stl`, mimeType: "model/stl", buffer: mesh },
        model_name: name,
      },
    });
    expect(upload.status(), await upload.text()).toBe(202);
    const jobId: string = (await upload.json()).job_id;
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
    try {
      await expect
        .poll(
          async () => {
            const model: ModelRead = await (
              await page.request.get(`/api/v1/models/${modelId}`)
            ).json();
            return {
              cover: Boolean(model.thumbnail_url),
              previews: model.previews.kind === "artifact" ? model.previews.state : "none",
            };
          },
          { timeout: 60_000 },
        )
        .toEqual({ cover: true, previews: "disabled" });
      await angles.click();
      await expect(angles).toBeChecked();
      await expect(angles).toBeEnabled();
      await page.reload();
      await expect(angles).toBeChecked();
      await page.screenshot({ path: testInfo.outputPath("preview-settings.png"), fullPage: true });
      const activity = await page.request.get("/api/v1/admin/work/preview-activity");
      expect(activity.status()).toBe(200);
      const counts = await activity.json();
      expect(counts.total).toBeGreaterThanOrEqual(2);
      expect(counts.total).toBe(
        counts.completed + counts.remaining + counts.skipped + counts.failed,
      );
      await expect
        .poll(
          async () => {
            const model: ModelRead = await (
              await page.request.get(`/api/v1/models/${modelId}`)
            ).json();
            return model.previews.kind === "artifact" ? model.previews.state : "none";
          },
          { timeout: 180_000 },
        )
        .toBe("ready");
      async function viewIds() {
        const model: ModelRead = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
        return model.previews.kind === "artifact"
          ? model.previews.published?.views.map((view) => view.id)
          : null;
      }
      await expect.poll(viewIds).toEqual(["orbit-0", "orbit-1", "orbit-2", "orbit-3"]);
      await poles.click();
      await expect(poles).toBeChecked();
      await expect(poles).toBeEnabled();
      await page.reload();
      await expect(poles).toBeChecked();
      await expect
        .poll(viewIds, { timeout: 180_000 })
        .toEqual(["orbit-0", "orbit-1", "orbit-2", "orbit-3", "top", "bottom"]);
      const transferred: string[] = [];
      page.on("request", (request) => transferred.push(new URL(request.url()).pathname));
      await page.goto(`/?q=${name}`);
      const card = page
        .locator("main article")
        .filter({ has: page.locator(`[data-model-preview="${name}"]`) });
      await expect(card.locator("img")).toHaveAttribute("data-preview-view", "cover");
      await card.hover();
      for (const id of ["orbit-0", "orbit-1", "orbit-2"]) {
        await card.getByRole("button", { name: "Next preview", exact: true }).click();
        await expect(card.locator("img")).toHaveAttribute("data-preview-view", id);
      }
      for (const id of ["orbit-1", "orbit-0", "cover"]) {
        await card.getByRole("button", { name: "Previous preview", exact: true }).click();
        await expect(card.locator("img")).toHaveAttribute("data-preview-view", id);
      }
      await card.getByRole("button", { name: "Model views", exact: true }).click();
      const gallery = page.getByRole("dialog", { name: "Model views" });
      await gallery.getByRole("button", { name: "Bottom", exact: true }).click();
      await expect(gallery.locator("img[data-preview-view]")).toHaveAttribute(
        "data-preview-view",
        "bottom",
      );
      expect(transferred.some((path) => path.endsWith("/stl"))).toBe(false);
      expect(transferred.some((path) => path.includes("/previews/"))).toBe(true);
      await gallery.getByRole("button", { name: "Close", exact: true }).click();
      const settingsTab = await page.context().newPage();
      try {
        await settingsTab.goto("/settings?section=previews");
        const choice = previewMode(settingsTab, "One thumbnail");
        await expect(choice).toBeEnabled();
        await choice.click();
        await expect(choice).toBeChecked();
        await expect(choice).toBeEnabled();
        await page.bringToFront();
        await expect(card.getByRole("button", { name: "Next preview", exact: true })).toHaveCount(
          0,
        );
        await expect(card.locator("img")).toHaveAttribute("data-preview-view", "cover");
      } finally {
        await settingsTab.close();
      }
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
      await page.request.put("/api/v1/config", {
        data: { derivatives_previews_enabled: false, derivatives_previews_include_poles: false },
      });
    }
  });
});

test.describe("Generated Model views under bulk ingestion", () => {
  test("measures first-cover availability during bulk ingestion", async ({ page }, testInfo) => {
    test.setTimeout(180_000);
    const prefix = `e2e-preview-bulk-${Date.now()}`;
    const backend = resolve("../backend");
    const meshes = [0, 1, 2, 3].map((index) =>
      execFileSync(
        resolve(backend, ".venv/bin/python"),
        [
          "-c",
          "import sys,trimesh; m=trimesh.creation.icosphere(subdivisions=5); m.apply_scale(float(sys.argv[1])); sys.stdout.buffer.write(m.export(file_type='stl'))",
          String(1 + index + (Date.now() % 1_000_000) / 1_000_000),
        ],
        { cwd: backend },
      ),
    );
    const before = await page.request.get("/api/v1/config");
    expect(before.ok()).toBe(true);
    const { derivatives_previews_enabled: previewsWereEnabled } = await before.json();
    const models = new Set<number>();
    const samples = new Map<number, number>();
    try {
      const configured = await page.request.put("/api/v1/config", {
        data: { derivatives_previews_enabled: true },
      });
      expect(configured.ok()).toBe(true);
      expect(await configured.json()).toMatchObject({
        derivatives_mesh_enabled: true,
        derivatives_previews_enabled: true,
      });
      const started = performance.now();
      const jobs: string[] = [];
      // Wait for acceptance only. All four imports can run while the server
      // makes covers available, with fixture generation outside the measurement.
      for (const [index, buffer] of meshes.entries()) {
        const response = await page.request.post("/api/v1/ingest/model", {
          multipart: {
            file: { name: `${prefix}-${index}.stl`, mimeType: "model/stl", buffer },
          },
        });
        expect(response.status(), await response.text()).toBe(202);
        const { job_id }: JobAccepted = await response.json();
        jobs.push(job_id);
      }
      await expect
        .poll(
          () =>
            Promise.all(
              jobs.map(async (jobId) => {
                const receipt = await page.request.get(`/api/v1/jobs/${jobId}`);
                expect(receipt.ok()).toBe(true);
                const job: JobStatus = await receipt.json();
                const id = job.model_id;
                if (!id) return `ingestion: ${job.state}`;
                models.add(id);
                if (samples.has(id)) return "cover ready";
                const detail = await page.request.get(`/api/v1/models/${id}`);
                expect(detail.ok()).toBe(true);
                const model: ModelRead = await detail.json();
                if (!model.thumbnail_url) return `cover pending after ${job.state}`;
                expect((await page.request.get(model.thumbnail_url)).status()).toBe(200);
                samples.set(id, Math.round(performance.now() - started));
                return "cover ready";
              }),
            ),
          { timeout: 120_000 },
        )
        .toEqual(["cover ready", "cover ready", "cover ready", "cover ready"]);
      expect(samples.size).toBe(4);
      const milliseconds = [...samples.values()].sort((a, b) => a - b);
      console.info(
        "PREVIEW_BULK=" +
          JSON.stringify({ models: 4, trianglesEach: 20480, firstCoverMilliseconds: milliseconds }),
      );
      await expect
        .poll(
          async () => {
            const states = await Promise.all(
              Array.from(models, async (id) => {
                const model: ModelRead = await (
                  await page.request.get(`/api/v1/models/${id}`)
                ).json();
                return model.previews.kind === "artifact" ? model.previews.state : "none";
              }),
            );
            return states;
          },
          { timeout: 120_000 },
        )
        .toEqual(["ready", "ready", "ready", "ready"]);
    } catch (error) {
      // Capture the producer state before cleanup removes the pending Artifacts.
      const observed = await Promise.allSettled(
        Array.from(models, async (id) => {
          const response = await page.request.get(`/api/v1/models/${id}`);
          if (!response.ok()) return { id, status: response.status() };
          const model: ModelRead = await response.json();
          const files = await Promise.all(
            model.files.map(async (file) => {
              const result = await page.request.get(`/api/v1/files/${file.id}/derivatives`);
              if (!result.ok()) return { id: file.id, status: result.status() };
              const derivatives: DerivativeRead[] = await result.json();
              return { id: file.id, derivatives };
            }),
          );
          return { id, files };
        }),
      );
      await testInfo.attach("bulk-preview-derivatives", {
        body: JSON.stringify(observed, null, 2),
        contentType: "application/json",
      });
      throw error;
    } finally {
      for (const id of models) await page.request.delete(`/api/v1/models/${id}`);
      const restored = await page.request.put("/api/v1/config", {
        data: { derivatives_previews_enabled: previewsWereEnabled },
      });
      expect(restored.ok()).toBe(true);
    }
  });
});
