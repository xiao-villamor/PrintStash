/** Production viewer lifetimes. Timings are observations, never budgets. */
import { expect, test, type Page } from "@playwright/test";
import type { Server } from "node:http";
import { cpus, totalmem } from "node:os";

import { PREVIEW_PREFERENCES_STORAGE_KEY } from "../../src/lib/preview-preferences";
import { resetMockApiState, startMockApi } from "../e2e/mock-api";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { assets, layers, serveViewers } from "./_viewer-assets";
import { frameIntervals, observeViewer, openViewer, orbit } from "./_viewer-metrics";

let api: Server;
test.beforeAll(async () => {
  api = await startMockApi(Number(process.env.PERF_API_PORT ?? 4220));
});
test.afterAll(async () => {
  await new Promise<void>((resolve, reject) =>
    api.close((error) => (error ? reject(error) : resolve())),
  );
});

async function setup(page: Page, meshRenderer: "webgl" | "webgpu") {
  resetMockApiState();
  await serveViewers(page);
  await page.addInitScript(observeViewer);
  await page.addInitScript(
    ({ key, meshRenderer }) => {
      localStorage.setItem("printstash.token", "test-token");
      localStorage.setItem(
        "printstash.user",
        JSON.stringify({ id: 1, username: "tester", email: null, is_superuser: true }),
      );
      localStorage.setItem(key, JSON.stringify({ meshRenderer, previewQuality: "performance" }));
    },
    { key: PREVIEW_PREFERENCES_STORAGE_KEY, meshRenderer },
  );
  await page.goto("/library/similar");
  await collapseNavigationSidebar(page);
}

async function resources(page: Page) {
  const session = await page.context().newCDPSession(page);
  try {
    const { usedSize } = await session.send("Runtime.getHeapUsage");
    return {
      jsHeapBytes: usedSize,
      webgpuDevices: await page.evaluate(() => window.viewerGpu.devices),
      canvases: await page.locator("canvas").count(),
      workers: page.workers().length,
    };
  } finally {
    await session.detach();
  }
}

// device.lost may arrive after navigation. Bound this observation without
// failing the measurement or interpreting pending notifications as leaks.
async function afterClose(page: Page) {
  const closed = await resources(page);
  if (!closed.webgpuDevices) return closed;
  const tail = await page.evaluate(async () => {
    const start = performance.now();
    while (window.viewerGpu.devices && performance.now() - start < 3000)
      await new Promise(requestAnimationFrame);
    return { ms: performance.now() - start, webgpuDevices: window.viewerGpu.devices };
  });
  return { ...closed, tail };
}

async function graphics(page: Page) {
  return page.evaluate(() => {
    const mesh = document.querySelector<HTMLElement>("[data-mesh-backend]");
    const canvas = document.querySelector("canvas");
    if (!canvas) throw new Error("Missing viewer canvas");
    const backend = mesh?.dataset.meshBackend ?? "webgl";
    const gl = backend === "webgl" ? canvas.getContext("webgl2") : null;
    const debug = gl?.getExtension("WEBGL_debug_renderer_info");
    const gpu = window.viewerGpu;
    return {
      backend,
      fallback: mesh?.dataset.rendererFallback,
      width: canvas.width,
      height: canvas.height,
      renderer: gl && debug ? String(gl.getParameter(debug.UNMASKED_RENDERER_WEBGL)) : gpu.renderer,
      architecture: gpu.architecture,
      webgl2: Boolean(gl),
    };
  });
}

// In comparison mode the grid is hidden. Count foreground relative to each
// canvas corner to tolerate subpixel rounding at the edges of the two panes.
async function areas(page: Page) {
  const images = await Promise.all(
    (await page.locator("canvas").all()).map(async (canvas) =>
      (await canvas.screenshot()).toString("base64"),
    ),
  );
  return page.evaluate(
    async (sources) =>
      Promise.all(
        sources.map(async (src) => {
          const image = new Image();
          image.src = "data:image/png;base64," + src;
          await image.decode();
          const ctx = new OffscreenCanvas(image.width, image.height).getContext("2d");
          if (!ctx) throw new Error("Missing pixel reader");
          ctx.drawImage(image, 0, 0);
          const { data } = ctx.getImageData(0, 0, image.width, image.height);
          const background = data[4 * (image.width * 5 + 5)];
          let area = 0;
          for (let i = 0; i < data.length; i += 4) if (Math.abs(data[i] - background) > 20) area++;
          return area;
        }),
      ),
    images,
  );
}

async function compare(page: Page, backend: string) {
  const canvases = page.locator("canvas");
  await expect(page.getByRole("button", { name: "Side by side" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  const previews = page.getByRole("group", { name: "Comparison previews" });
  await expect(previews).toContainText("box-20.stl");
  await expect(previews).toContainText("box-40.stl");
  const [small, large] = await areas(page);
  expect(small).toBeGreaterThan(0);
  expect(large / small).toBeCloseTo(4, 0);
  const scale = page.getByRole("checkbox", { name: "Compensate scale" });
  await scale.click();
  await expect(scale).toBeChecked();
  // Damping may still be active while Playwright reads the two canvases.
  const aligned = async () => {
    const [a, b] = await areas(page);
    return a > 0 && Math.abs(a - b) / a < 0.02;
  };
  await expect.poll(aligned, { timeout: 15000 }).toBe(true);
  const before = await canvases.nth(1).screenshot();
  const rotationMs = await orbit(page, canvases.first());
  await expect.poll(async () => (await canvases.nth(1).screenshot()).equals(before)).toBe(false);
  await expect.poll(aligned, { timeout: 15000 }).toBe(true);
  await scale.click();
  const overlay = page.getByRole("button", { name: "Overlay meshes" });
  const timing = await openViewer(page, overlay, "overlay");
  await expect(overlay).toHaveAttribute("aria-pressed", "true");
  await expect(canvases).toHaveCount(1);
  const full = await canvases.screenshot();
  const device = await graphics(page);
  expect(device.backend).toBe(backend);
  await scale.click();
  await expect.poll(async () => (await canvases.screenshot()).equals(full)).toBe(false);
  return {
    small,
    large,
    rotationMs,
    overlay: { ...timing, graphics: device, rotationMs: await orbit(page, canvases) },
  };
}

async function toolpath(page: Page) {
  const preview = page.getByRole("region", { name: "Preview", exact: true });
  const toggle = preview.getByRole("button", { name: "G-code", exact: true });
  const timing = await openViewer(page, toggle, "toolpath");
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  expect(timing.workers[0]).toMatchObject({ extrusions: layers * 4 });
  const device = await graphics(page);
  expect(device.webgl2).toBe(true);
  const slider = preview.getByRole("slider", { name: "Current layer" });
  await expect(slider).toHaveValue(String(layers - 1));
  const canvas = preview.locator("canvas");
  const before = await canvas.screenshot();
  await slider.focus();
  const layerMs = await frameIntervals(page, async () => {
    for (let i = 0; i < 24; i++) await page.keyboard.press("ArrowLeft");
  });
  await expect(slider).toHaveValue(String(layers - 1 - 24));
  await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(false);
  return { ...timing, graphics: device, layerMs, rotationMs: await orbit(page, canvas) };
}

// Same software adapters as the isolated mesh contracts, including WebGPU.
test.use({
  launchOptions: {
    args: [
      "--enable-unsafe-webgpu",
      "--use-angle=swiftshader",
      "--use-webgpu-adapter=swiftshader",
      "--enable-features=Vulkan",
      "--use-vulkan=swiftshader",
      "--disable-vulkan-surface",
    ],
  },
});
for (const backend of ["webgl", "webgpu"] as const) {
  test.describe(backend, () => {
    for (const mode of backend === "webgl" ? ["single", "pair", "toolpath"] : ["single", "pair"]) {
      test(mode + " viewer lifecycle", async ({ page, browser }, info) => {
        await setup(page, backend);
        const link = page.getByRole("link", {
          name: mode === "pair" ? "Compare" : "Bracket",
          exact: true,
        });
        await expect(link).toBeVisible();
        const baseline = await resources(page);
        const cycles = [];
        // Cold viewer modules on the first visit, then the same document. The
        // overlay always reuses A, and the G-code tab follows the default mesh.
        for (const cache of ["first", "repeat"]) {
          const timing = await openViewer(page, link, mode === "pair" ? "pair" : "single");
          const device = await graphics(page);
          if (device.backend !== backend) {
            expect(backend).toBe("webgpu");
            expect(device.fallback).toBeTruthy();
          }
          await expect(page.locator(`[data-mesh-backend="${device.backend}"]`)).toHaveCount(
            mode === "pair" ? 2 : 1,
          );
          await expect(
            page.getByRole("button", { name: "Toggle sidebar", exact: true }),
          ).toHaveAttribute("aria-expanded", "false");
          const sample =
            mode === "toolpath"
              ? await toolpath(page)
              : {
                  ...timing,
                  graphics: device,
                  ...(mode === "pair"
                    ? await compare(page, device.backend)
                    : { rotationMs: await orbit(page, page.locator("canvas")) }),
                };
          await page.goBack();
          await expect(link).toBeVisible();
          await expect(page.locator("canvas")).toHaveCount(0);
          cycles.push({ cache, sample, closed: await afterClose(page) });
        }
        console.log(
          "VIEWER " +
            JSON.stringify({
              mode,
              requested: backend,
              build: info.project.name,
              quality: "performance",
              httpCache: "disabled by routing",
              viewport: page.viewportSize(),
              repeat: info.repeatEachIndex,
              browser: browser.version(),
              cpu: cpus()[0].model,
              ram: totalmem(),
              assets,
              baseline,
              cycles,
            }),
        );
      });
    }
  });
}

test.describe("cancelled downloads", () => {
  for (const mode of ["single", "toolpath"] as const) {
    test(`reopens ${mode} after cancellation`, async ({ page }) => {
      await setup(page, "webgl");
      const link = page.getByRole("link", { name: "Bracket", exact: true });
      const preview = page.getByRole("region", { name: "Preview", exact: true });
      const toggle = preview.getByRole("button", { name: "G-code", exact: true });
      if (mode === "toolpath") await openViewer(page, link, "single");
      const path = mode === "single" ? "**/files/1/stl" : "**/files/3/toolpath";
      const pending = page.waitForRequest(path);
      const barrier = Promise.withResolvers<void>();
      await page.route(
        path,
        async (route) => {
          await barrier.promise;
          await route.fallback();
        },
        { times: 1 },
      );
      const action = mode === "single" ? link : toggle;
      try {
        await action.click();
        const request = await pending;
        const failure = page.waitForEvent("requestfailed", (r) => r === request);
        if (mode === "single") await page.goBack();
        else await preview.getByRole("button", { name: "3D model", exact: true }).click();
        await expect(action).toBeVisible();
        barrier.resolve();
        expect((await failure).failure()?.errorText).toContain("ABORTED");
      } finally {
        barrier.resolve();
      }
      if (mode === "toolpath") {
        await expect(page.locator("[data-mesh-backend]")).toHaveCount(1);
        await expect(page.getByRole("status", { name: "Loading 3D preview" })).toHaveCount(0);
      }
      const recovery = await openViewer(page, action, mode);
      await expect(preview.getByRole("button", { name: "Screenshot", exact: true })).toBeEnabled();
      console.log("RECOVERY " + JSON.stringify({ mode, recovery }));
    });
  }
});
