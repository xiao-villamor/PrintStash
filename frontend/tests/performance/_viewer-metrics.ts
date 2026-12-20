/** Browser-clock observations. No renderer, worker or reply is substituted. */
import { expect, type Locator, type Page } from "@playwright/test";
import type { StlParseReply } from "../../src/lib/stl-parser-types";
import type { ToolpathWorkerReply } from "../../src/lib/gcode-worker-protocol";

type Parse = { start: number; end: number } & (
  | { triangles: number }
  | { extrusions: number; travels: number }
);
declare global {
  interface Window {
    viewerGpu: { devices: number; architecture?: string; renderer?: string };
    viewerSample: { start: number; parses: Parse[]; toolpathDraw: number; frames: number[] };
  }
}

export function observeViewer() {
  performance.setResourceTimingBufferSize(2000);
  // Same request/loss boundary as stl-viewer-lifecycle, without inducing loss.
  window.viewerGpu = { devices: 0 };
  if ("gpu" in navigator) {
    const request = GPUAdapter.prototype.requestDevice;
    GPUAdapter.prototype.requestDevice = async function (...args) {
      const device = await request.apply(this, args);
      window.viewerGpu.devices++;
      window.viewerGpu.architecture = this.info.architecture;
      window.viewerGpu.renderer = this.info.description;
      void device.lost.then(() => {
        window.viewerGpu.devices--;
      });
      return device;
    };
  }
  window.Worker = class extends Worker {
    constructor(...args: ConstructorParameters<typeof Worker>) {
      const start = performance.now();
      super(...args);
      const sample = window.viewerSample;
      if (!sample) return;
      this.addEventListener(
        "message",
        ({ data }: MessageEvent<StlParseReply | ToolpathWorkerReply>) => {
          if (!(data instanceof Object)) return;
          const end = performance.now();
          if ("state" in data && data.state === "parsed") {
            sample.parses.push({ start, end, triangles: data.positions.length / 9 });
          } else if ("kind" in data && data.kind === "ready") {
            sample.parses.push({
              start,
              end,
              extrusions: data.data.extrudePositions.length / 6,
              travels: data.data.travelPositions.length / 6,
            });
          }
        },
        { once: true },
      );
    }
  };
  // The layer controls mount before the canvas draws. Watch the actual instanced
  // extrusion draw, not the grid or the appearance of the slider.
  const gl = WebGL2RenderingContext.prototype;
  const draw = gl.drawElementsInstanced;
  gl.drawElementsInstanced = function (...args) {
    draw.apply(this, args);
    const sample = window.viewerSample;
    if (
      sample &&
      !sample.toolpathDraw &&
      sample.parses.some((p) => "extrusions" in p && p.extrusions === args[4])
    ) {
      sample.toolpathDraw = performance.now();
    }
  };
}

export async function openViewer(
  page: Page,
  action: Locator,
  mode: "single" | "pair" | "overlay" | "toolpath",
) {
  await action.evaluate((element) => {
    element.addEventListener(
      "click",
      () => {
        window.viewerSample = { start: performance.now(), parses: [], toolpathDraw: 0, frames: [] };
      },
      { once: true, capture: true },
    );
  });
  await action.click();
  // First observation of all fitted meshes (onAfterRender removes the status)
  // or the first toolpath draw. Worker durations include startup and messaging.
  const ready = await page.waitForFunction((view) => {
    const { parses, toolpathDraw, start } = window.viewerSample;
    const count = view === "pair" ? 2 : 1;
    if (parses.length < count) return false;
    if (
      view === "toolpath"
        ? !toolpathDraw
        : document.querySelectorAll("[data-mesh-backend]").length !== count ||
          document.querySelector('[aria-label="Loading 3D preview"]')
    )
      return false;
    // Keep the first extrusion draw timestamp even if Playwright polls later.
    const readyAt = view === "toolpath" ? toolpathDraw : performance.now();
    const downloads = performance
      .getEntriesByType("resource")
      .filter(
        (entry) => entry.startTime >= start && /\/files\/\d+\/(stl|toolpath)$/.test(entry.name),
      )
      .map((entry) => ({
        file: new URL(entry.name).pathname,
        offsetMs: entry.startTime - start,
        ms: entry.duration,
      }));
    return {
      downloads,
      workers: parses.map(({ start: from, end, ...size }) => ({
        ...size,
        offsetMs: from - start,
        ms: end - from,
      })),
      afterLastReplyMs: readyAt - Math.max(...parses.map((p) => p.end)),
      firstFrameMs: readyAt - start,
    };
  }, mode);
  const metrics = await ready.jsonValue();
  if (!metrics) throw new Error("Missing viewer timings");
  const files = {
    single: ["1/stl"],
    pair: ["1/stl", "2/stl"],
    overlay: ["2/stl"],
    toolpath: ["3/toolpath"],
  }[mode];
  expect(metrics.downloads.map((d) => d.file).sort()).toEqual(
    files.map((file) => "/api/v1/files/" + file),
  );
  return metrics;
}

// rAF cadence during input, not GPU completion or display presentation.
export async function frameIntervals(page: Page, gesture: () => Promise<void>) {
  await page.evaluate(() => {
    const frames: number[] = [];
    window.viewerSample.frames = frames;
    const tick = () => {
      if (window.viewerSample.frames !== frames) return;
      frames.push(performance.now());
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await gesture();
  const samples = await page.evaluate(
    () =>
      new Promise<number[]>((resolve) =>
        requestAnimationFrame(() => {
          const times = window.viewerSample.frames;
          window.viewerSample.frames = [];
          resolve(times.slice(1).map((t, i) => t - times[i]));
        }),
      ),
  );
  expect(samples.length).toBeGreaterThan(0);
  return samples;
}

export async function dragToOrbit(page: Page, canvas: Locator) {
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  if (!box) throw new Error("Missing viewer canvas");
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  const intervals = await frameIntervals(page, () =>
    page.mouse.move(x + 120, y + 48, { steps: 12 }),
  );
  await page.mouse.up();
  return intervals;
}

export async function orbit(page: Page, canvas: Locator) {
  const before = await canvas.screenshot();
  const intervals = await dragToOrbit(page, canvas);
  // The gesture spans multiple frames. Compare the first post-drag capture
  // directly. On software WebGL the capture itself can outlast a poll.
  const after = await canvas.screenshot();
  expect(after.equals(before), "Orbit should change the rendered view").toBe(false);
  return intervals;
}
