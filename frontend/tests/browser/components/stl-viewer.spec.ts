/** Native viewer lifecycle contracts under StrictMode, without application persistence. */
import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { silhouetteAreaRatio } from "../../similarity-pixels";
import type {} from "../../browser-fixtures/stl-viewer";
import type {} from "../../browser-fixtures/stl-viewer-lifecycle";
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

async function appearance(page: Page, backend: string, mode: string) {
  await page.goto(
    "/tests/browser-fixtures/stl-viewer-lifecycle.html?hold=1&backend=" + backend + "&mode=" + mode,
  );
  await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
  const pending = page.evaluate(() => window.meshLifecycleCheck.runCycles(1));
  await expect(page.locator("body")).toHaveAttribute("data-viewer-ready", "true");
  const png = await page.locator("canvas").screenshot();
  const pixels = await page.evaluate(async (bytes) => {
    const bitmap = await createImageBitmap(
      new Blob([new Uint8Array(bytes)], { type: "image/png" }),
    );
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
    const context = canvas.getContext("2d");
    if (context === null) throw new Error("pixel_control_canvas_unavailable");
    context.drawImage(bitmap, 0, 0);
    bitmap.close();
    const rgba = context.getImageData(0, 0, canvas.width, canvas.height).data;
    let foreground = 0;
    let energy = 0;
    for (let offset = 0; offset < rgba.length; offset += 4) {
      const red = Math.abs(rgba[offset]! - rgba[0]!);
      const green = Math.abs(rgba[offset + 1]! - rgba[1]!);
      const blue = Math.abs(rgba[offset + 2]! - rgba[2]!);
      if (Math.max(red, green, blue) > 6) foreground += 1;
      energy += red + green + blue;
    }
    return { foreground, energy };
  }, Array.from(png));
  await page.evaluate(() => window.meshLifecycleCheck.releaseViewer());
  await pending;
  return pixels;
}

test.describe("STLViewer", () => {
  test("waits for a rendered mesh before announcing readiness", async ({ page }) => {
    await page.goto(
      "/tests/browser-fixtures/stl-viewer-lifecycle.html?backend=webgpu&pauseFrame=1",
    );
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    const pending = page.evaluate(() => window.meshLifecycleCheck.runCycles(1));
    await expect(page.locator("body")).toHaveAttribute("data-draw-requested", "true");

    await expect(page.locator("body")).toHaveAttribute("data-viewer-ready", "false");
    await page.evaluate(() => window.meshLifecycleCheck.releaseFrame());

    await expect(page.locator("body")).toHaveAttribute("data-viewer-ready", "true");
    await pending;
  });

  for (const backend of ["webgl", "webgpu"]) {
    test(
      "isolates a pending " + backend + " capture during comparison replacement",
      async ({ page }) => {
        await page.goto(
          "/tests/browser-fixtures/stl-viewer-lifecycle.html?pair=1&backend=" + backend,
        );
        const body = page.locator("body");
        await expect(body).toHaveAttribute("data-left", "/full.stl");
        await expect(body).toHaveAttribute("data-peer", "/peer.stl");
        const canvases = page.locator(`[data-mesh-backend="${backend}"] canvas`);
        await expect(canvases).toHaveCount(2);
        const peer = canvases.nth(1);
        const original = await peer.screenshot();
        await peer.evaluate((canvas) => canvas.setAttribute("data-original", ""));

        await page.evaluate(() => window.meshPair.replaceDuringCapture());
        await expect(body).toHaveAttribute("data-left", "/half.stl");
        await expect(canvases).toHaveCount(2);
        await expect(peer).toHaveAttribute("data-original", "");
        expect((await peer.screenshot()).equals(original)).toBe(true);
        const half = await canvases.first().screenshot();
        expect(await silhouetteAreaRatio(page, half, original)).toBeCloseTo(0.25, 1);

        await page.mouse.move(960, 240);
        await page.mouse.down();
        await page.mouse.move(1080, 288, { steps: 12 });
        await page.mouse.up();
        await expect.poll(async () => (await peer.screenshot()).equals(original)).toBe(false);
        await expect
          .poll(async () => (await canvases.first().screenshot()).equals(half))
          .toBe(false);
        expect(await page.evaluate(() => window.meshPair.finishCapture())).toBe(
          "renderer_disposed",
        );
        expect(await page.evaluate(() => window.meshPair.captureReplacement())).toBeGreaterThan(0);
        await page.evaluate(() => window.meshPair.close());
        await expect(page.locator("canvas")).toHaveCount(0);
      },
    );

    test("renders translucent " + backend + " x-ray pixels", async ({ page }) => {
      const solid = await appearance(page, backend, "solid");

      const xray = await appearance(page, backend, "xray");

      expect(xray.energy).toBeGreaterThan(solid.energy * 0.1);
      expect(xray.energy).toBeLessThan(solid.energy * 0.9);
    });

    test("renders sparse " + backend + " wireframe pixels", async ({ page }) => {
      const solid = await appearance(page, backend, "solid");

      const wireframe = await appearance(page, backend, "wireframe");

      expect(wireframe.foreground).toBeGreaterThan(0);
      expect(wireframe.foreground).toBeLessThan(solid.foreground * 0.25);
    });

    test("aligns the scaled " + backend + " overlay", async ({ page }) => {
      await page.goto(
        "/tests/browser-fixtures/stl-viewer-lifecycle.html?overlay=1&backend=" + backend,
      );
      await expect(page.locator("body")).toHaveAttribute("data-ready", "true");

      await page.evaluate(() => window.meshLifecycleCheck.runCycles(1));

      expect(await page.evaluate(() => window.meshLifecycleCheck.alignmentBounds())).toEqual(
        Array.from({ length: 2 }, () => [
          expect.closeTo(-10 / 3, 5),
          expect.closeTo(-5, 5),
          expect.closeTo(-5 / 3, 5),
          expect.closeTo(10 / 3, 5),
          expect.closeTo(5, 5),
          expect.closeTo(5 / 3, 5),
        ]),
      );
    });

    test(
      "releases " + backend + " resources across repeated viewer lifecycles",
      async ({ page }) => {
        await page.goto("/tests/browser-fixtures/stl-viewer-lifecycle.html?backend=" + backend);
        await expect(page.locator("body")).toHaveAttribute("data-ready", "true");

        const resources = await page.evaluate(() => window.meshLifecycleCheck.runCycles(5));

        expect(resources).toEqual(
          Array.from({ length: 5 }, () => ({
            workers: 0,
            devices: 0,
            geometries: 0,
            materials: 0,
            objectUrls: 0,
          })),
        );
      },
    );
  }

  test("retires controls while changing renderer preference", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?delayDevice=1");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");

    await page.evaluate(() => window.meshViewerCheck.selectRenderer("webgpu"));

    await expect(page.locator("body")).toHaveAttribute("data-device-requested", "true");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "false");
    await page.evaluate(() => window.meshViewerCheck.releaseDevice());
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    await page.evaluate(() => window.meshViewerCheck.close());
  });

  test("parses ASCII STL through its native worker", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?ascii=1");

    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    await expect(page.locator("body")).toHaveAttribute("data-geometry-size", "6");
    await page.evaluate(() => window.meshViewerCheck.close());
  });

  test("synchronizes comparison camera movement", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?compare=1");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    const canvases = page.locator("canvas");
    const before = await canvases.first().screenshot();

    await page.evaluate(() => window.meshViewerCheck.zoom());

    await expect
      .poll(async () => {
        const primary = await canvases.first().screenshot();
        const peer = await canvases.nth(1).screenshot();
        return !primary.equals(before) && primary.equals(peer);
      })
      .toBe(true);
    await page.evaluate(() => window.meshViewerCheck.close());
  });

  const captures = [
    ...["webgl", "webgpu"].flatMap((backend) =>
      [1, 2, 3].map((scale) => ({ backend, scale, mode: "solid" })),
    ),
    { backend: "webgpu", scale: 2, mode: "xray" },
    { backend: "webgpu", scale: 2, mode: "wireframe" },
  ];
  for (const { backend, scale, mode } of captures) {
    test("exports " + mode + " PNG using " + backend + " at scale " + scale, async ({ page }) => {
      await page.goto(
        "/tests/browser-fixtures/stl-viewer.html?backend=" +
          backend +
          "&mode=" +
          mode +
          "&scale=" +
          scale,
      );
      await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
      const download = page.waitForEvent("download");

      await page.evaluate(() => window.meshViewerCheck.screenshot());

      const file = await (await download).path();
      expect(file).not.toBeNull();
      const png = await readFile(file!);
      expect(png.subarray(1, 4).toString()).toBe("PNG");
      expect(png.readUInt32BE(16)).toBe(640 * scale);
      expect(png.readUInt32BE(20)).toBe(480 * scale);
      await page.evaluate(() => window.meshViewerCheck.close());
    });
  }

  for (const backend of ["webgl", "webgpu"]) {
    test("orbits the " + backend + " camera", async ({ page }) => {
      await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=" + backend);
      await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
      const initial = await page.evaluate(() => window.meshViewerCheck.pose());

      await page.mouse.move(320, 240);
      await page.mouse.down();
      await page.mouse.move(420, 290, { steps: 12 });
      await page.mouse.up();

      await expect
        .poll(async () => (await page.evaluate(() => window.meshViewerCheck.pose()))?.position)
        .not.toEqual(initial!.position);
      await page.evaluate(() => window.meshViewerCheck.close());
    });

    test("orbits the " + backend + " camera beneath the mesh", async ({ page }) => {
      await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=" + backend);
      await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
      const initial = await page.evaluate(() => window.meshViewerCheck.pose());
      expect(initial!.position[1]).toBeGreaterThan(initial!.target[1]);

      await page.mouse.move(320, 300);
      await page.mouse.down();
      await page.mouse.move(320, 180, { steps: 12 });
      await page.mouse.up();

      await expect
        .poll(async () => {
          const pose = await page.evaluate(() => window.meshViewerCheck.pose());
          return pose!.position[1] - pose!.target[1];
        })
        .toBeLessThan(0);
      await page.evaluate(() => window.meshViewerCheck.close());
    });

    test(
      "keeps the " + backend + " camera off the vertical axis below the mesh",
      async ({ page }) => {
        await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=" + backend);
        await expect(page.locator("body")).toHaveAttribute("data-ready", "true");

        await page.mouse.move(320, 460);
        await page.mouse.down();
        await page.mouse.move(320, 20, { steps: 24 });
        await page.mouse.up();

        await expect
          .poll(async () => {
            const pose = await page.evaluate(() => window.meshViewerCheck.pose());
            const [x, y, z] = pose!.position.map((value, axis) => value - pose!.target[axis]!);
            return Math.atan2(Math.hypot(x!, z!), -y!);
          })
          .toBeCloseTo(0.02, 5);
        await page.evaluate(() => window.meshViewerCheck.close());
      },
    );

    test("pans the " + backend + " camera", async ({ page }) => {
      await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=" + backend);
      await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
      const initial = await page.evaluate(() => window.meshViewerCheck.pose());

      await page.mouse.move(320, 240);
      await page.mouse.down({ button: "right" });
      await page.mouse.move(420, 290, { steps: 12 });
      await page.mouse.up({ button: "right" });

      await expect
        .poll(async () => (await page.evaluate(() => window.meshViewerCheck.pose()))?.target)
        .not.toEqual(initial!.target);
      await page.evaluate(() => window.meshViewerCheck.close());
    });
  }

  for (const backend of ["webgl", "webgpu"]) {
    for (const operation of ["fit", "reset"]) {
      test(operation + " restores the " + backend + " camera framing", async ({ page }) => {
        await page.goto(
          "/tests/browser-fixtures/stl-viewer.html?backend=" +
            backend +
            (operation === "reset" ? "&reset=1" : ""),
        );
        await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
        const initial = await page.evaluate(() => window.meshViewerCheck.pose());
        await page.evaluate(() => window.meshViewerCheck.zoom());
        expect(await page.evaluate(() => window.meshViewerCheck.pose())).not.toEqual(initial);

        await page.evaluate(() => window.meshViewerCheck.fit());

        const fitted = await page.evaluate(() => window.meshViewerCheck.pose());
        expect(fitted).toEqual({
          position: initial!.position.map((value) => expect.closeTo(value, 10)),
          target: initial!.target.map((value) => expect.closeTo(value, 10)),
        });
        await page.evaluate(() => window.meshViewerCheck.close());
      });
    }
  }

  test("recovers the current camera after device loss", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=webgpu");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    await expect(page.locator("[data-mesh-backend]")).toHaveAttribute(
      "data-mesh-backend",
      "webgpu",
    );
    await page.evaluate(() => window.meshViewerCheck.zoom());
    const pose = await page.evaluate(() => window.meshViewerCheck.pose());

    await page.evaluate(() => window.meshViewerCheck.loseDevice());

    await expect(page.locator("[data-mesh-backend]")).toHaveAttribute("data-mesh-backend", "webgl");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    await expect(page.locator("[data-mesh-backend]")).toHaveAttribute(
      "data-renderer-fallback",
      "device_lost",
    );
    expect(pose).not.toBeNull();
    const restored = await page.evaluate(() => window.meshViewerCheck.pose());
    expect(restored).toEqual({
      position: pose!.position.map((value) => expect.closeTo(value, 10)),
      target: pose!.target.map((value) => expect.closeTo(value, 10)),
    });
    const download = page.waitForEvent("download");
    await page.evaluate(() => window.meshViewerCheck.screenshot());
    expect((await download).suggestedFilename()).toBe("model.png");
    await page.evaluate(() => window.meshViewerCheck.close());
  });

  test("releases initialization completed after unmount", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=webgpu&delayDevice=1");
    await expect(page.locator("body")).toHaveAttribute("data-device-requested", "true");

    await page.evaluate(() => window.meshViewerCheck.close());
    await page.evaluate(() => window.meshViewerCheck.releaseDevice());

    await expect(page.locator("body")).toHaveAttribute("data-device-released", "destroyed");
    await expect(page.locator("canvas")).toHaveCount(0);
  });

  test("releases the device when the viewer closes", async ({ page }) => {
    await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=webgpu");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");

    await page.evaluate(() => window.meshViewerCheck.close());

    await expect(page.locator("body")).toHaveAttribute("data-device-released", "destroyed");
    await expect(page.locator("canvas")).toHaveCount(0);
  });

  test("recovers from an unavailable WebGPU adapter", async ({ page }) => {
    await page.addInitScript(() => {
      navigator.gpu.requestAdapter = async () => null;
    });
    await page.goto("/tests/browser-fixtures/stl-viewer.html?backend=webgpu");

    await expect(page.locator("[data-mesh-backend]")).toHaveAttribute(
      "data-renderer-fallback",
      "initialization_failed",
    );
    await expect(page.locator("[data-mesh-backend]")).toHaveAttribute("data-mesh-backend", "webgl");
    await expect(page.locator("body")).toHaveAttribute("data-ready", "true");
    const download = page.waitForEvent("download");
    await page.evaluate(() => window.meshViewerCheck.screenshot());
    expect((await download).suggestedFilename()).toBe("model.png");
    await page.evaluate(() => window.meshViewerCheck.close());
  });
});
