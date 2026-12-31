/** Production viewer lifetimes. Timings are observations, never budgets. */
import { expect, test, type Page } from "@playwright/test";
import type { Server } from "node:http";
import { cpus, totalmem } from "node:os";

import { PREVIEW_PREFERENCES_STORAGE_KEY } from "../../src/lib/preview-preferences";
import { resetMockApiState, startMockApi } from "../e2e/mock-api";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { assets, layers, serveViewers } from "./_viewer-assets";
import { dragToOrbit, frameIntervals, observeViewer, openViewer, orbit } from "./_viewer-metrics";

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

// Compare both silhouettes in one frame. Separate element screenshots can
// sample different points in the camera's damping motion.
async function capturePair(page: Page) {
  const panes = await page.locator("canvas").evaluateAll((canvases) =>
    canvases.map((canvas) => {
      const { left, top, right, bottom } = canvas.getBoundingClientRect();
      if (left < 0 || top < 0 || right > innerWidth || bottom > innerHeight)
        throw new Error("Comparison canvas outside the viewport");
      // Sample only complete pixels inside each pane.
      const x = Math.ceil(left);
      const y = Math.ceil(top);
      return { x, y, width: Math.floor(right) - x, height: Math.floor(bottom) - y };
    }),
  );
  expect(panes).toHaveLength(2);
  const frame = (await page.screenshot()).toString("base64");
  return page.evaluate(
    async ({ frame, panes }) => {
      const image = new Image();
      image.src = "data:image/png;base64," + frame;
      await image.decode();
      return panes.map(({ x, y, width, height }) => {
        const pane = document.createElement("canvas");
        pane.width = width;
        pane.height = height;
        const ctx = pane.getContext("2d");
        if (!ctx) throw new Error("Missing pixel reader");
        ctx.drawImage(image, -x, -y);
        const { data } = ctx.getImageData(0, 0, width, height);
        const background = data[4 * (width * 5 + 5)];
        let area = 0;
        for (let i = 0; i < data.length; i += 4) if (Math.abs(data[i] - background) > 20) area++;
        return { area, pixels: pane.toDataURL() };
      });
    },
    { frame, panes },
  );
}

async function alignedPair(page: Page) {
  let pair: Awaited<ReturnType<typeof capturePair>> = [];
  await expect
    .poll(
      async () => {
        pair = await capturePair(page);
        const [{ area: a }, { area: b }] = pair;
        return a > 0 && Math.abs(a - b) / a < 0.02;
      },
      { timeout: 15000 },
    )
    .toBe(true);
  return pair;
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
  const [{ area: small }, { area: large }] = await capturePair(page);
  expect(small).toBeGreaterThan(0);
  expect(large / small).toBeCloseTo(4, 0);
  const scale = page.getByRole("checkbox", { name: "Compensate scale" });
  await scale.click();
  await expect(scale).toBeChecked();
  const before = await alignedPair(page);
  const rotationMs = await dragToOrbit(page, canvases.first());
  const after = await alignedPair(page);
  expect(after[0].pixels === before[0].pixels, "Orbit should change the first view").toBe(false);
  expect(after[1].pixels === before[1].pixels, "The second view should follow the orbit").toBe(
    false,
  );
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
