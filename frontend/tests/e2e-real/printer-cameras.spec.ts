/** A browser operator can verify the physical printer shown by each configured camera. */
import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import type { Locator, Page } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { cameraAddressPending } from "./camera-network";
import { authBundleFor, authedContext, expect, test as base } from "./helpers";
import { collapseNavigationSidebar } from "./util";

const docker = promisify(execFile);
const fixturePath = fileURLToPath(new URL("./camera-source.py", import.meta.url));

async function frameColor(frame: Locator) {
  return frame.evaluate(async (element: HTMLImageElement) => {
    await element.decode();
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Cannot read camera frame");
    context.drawImage(element, 0, 0, 1, 1);
    const [red, green, blue] = Array.from(context.getImageData(0, 0, 1, 1).data);
    return red > green && red > blue ? "bed" : green > blue ? "nozzle" : "second";
  });
}

async function expectFrame(page: Page, name: string, color: string) {
  const frame = page.getByRole("img", { name: `${name} camera frame` });
  await expect(frame).toBeVisible();
  await expect.poll(() => frameColor(frame)).toBe(color);
  await expect(page.getByText(/^Captured at /)).toBeVisible();
}

async function captureEvidence(page: Page, label: string) {
  if (!process.env.PRINTSTASH_CAMERA_EVIDENCE) return;
  await mkdir(process.env.PRINTSTASH_CAMERA_EVIDENCE, { recursive: true });
  await page.screenshot({ path: `${process.env.PRINTSTASH_CAMERA_EVIDENCE}/${label}.png` });
}

async function addCamera(page: Page, name: string, source: string, color: string, gateway = false) {
  await page.getByRole("button", { name: "Add camera", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Add camera" });
  await dialog.getByLabel("Camera name").fill(name);
  if (gateway) await dialog.getByRole("radio", { name: "go2rtc gateway" }).check();
  await dialog.getByLabel("Camera URL").fill(source);
  if (!gateway) {
    await dialog.getByRole("radio", { name: "HTTP Basic" }).check();
    await dialog.getByLabel("Username").fill("camera");
    await dialog.getByLabel("Password", { exact: true }).fill("camera-test-password");
  }
  await dialog.getByRole("button", { name: "Test camera" }).click();
  await expectFrame(page, name, color);
  await captureEvidence(page, `test-${color}`);
  const endpoint = `/api/v1${new URL(page.url()).pathname}/cameras`;
  const [created] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === "POST" && new URL(response.url()).pathname === endpoint,
    ),
    dialog
      .getByRole("button", { name: "Save", exact: true })
      .click()
      .then(async () => {
        await expect(dialog).toHaveCount(0);
      }),
  ]);
  expect(created.status()).toBe(201);
}

const test = base.extend<Record<never, never>, { source: string }>({
  source: [
    async ({ browserName }, provide) => {
      const fixture = `printstash-camera-test-${browserName}-${Date.now()}`;
      const fixtureNetwork = process.env.PRINTSTASH_CAMERA_TEST_NETWORK ?? "bridge";
      const { stdout: id } = await docker("docker", [
        "run",
        "--rm",
        "-d",
        "--name",
        fixture,
        "--network",
        fixtureNetwork,
        "--mount",
        `type=bind,source=${fixturePath},target=/camera.py,readonly`,
        "python:3.14.10-slim-trixie",
        "python",
        "/camera.py",
      ]);
      try {
        const { stdout } = await docker("docker", [
          "inspect",
          "-f",
          "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
          id.trim(),
        ]);
        const source = `http://${stdout.trim()}:8090`;
        await expect
          .poll(async () => (await fetch(`${source}/health`).catch(() => null))?.status)
          .toBe(204);

        const addresses = "/proc/net/if_inet6";
        if (existsSync(addresses)) {
          const { stdout: link } = await docker("docker", [
            "exec",
            id.trim(),
            "cat",
            "/sys/class/net/eth0/iflink",
          ]);
          const peer = Number(link.trim());
          expect(peer, "Docker camera peer interface index").toBeGreaterThan(0);
          await expect
            .poll(async () => cameraAddressPending(peer, await readFile(addresses, "utf8")))
            .toBe(false);
        }
        await provide(source);
      } finally {
        await docker("docker", ["rm", "-f", id.trim()]);
      }
    },
    { scope: "worker", auto: true },
  ],
});

test.describe("printer cameras", () => {
  test.skip(
    process.platform !== "linux",
    "The host must be able to reach the camera container's private IP.",
  );

  let cleanup: (() => Promise<void>) | undefined;

  test.afterEach(async () => {
    const release = cleanup;
    cleanup = undefined;
    await release?.();
  });

  test("@critical opens the verified camera for each printer @pr-smoke", async ({
    source,
    page,
    browser,
    baseURL,
  }) => {
    test.setTimeout(180_000);
    const suffix = Date.now();
    const printerIds: number[] = [];
    let userId: number | undefined;
    cleanup = async () => {
      await Promise.all(printerIds.map((id) => page.request.delete(`/api/v1/printers/${id}`)));
      if (userId) await page.request.delete(`/api/v1/admin/users/${userId}`);
    };
    const gateway = Boolean(process.env.VAULT_CAMERA_GATEWAY_URL);
    const printerNames = [`Workshop ${suffix}`, `Office ${suffix}`];
    for (const name of printerNames) {
      const result = await page.request.post("/api/v1/printers", {
        data: { name, provider: "moonraker", moonraker_url: "http://127.0.0.1:13" },
      });
      expect(result.ok()).toBe(true);
      printerIds.push((await result.json()).id);
    }
    const [workshop, office] = printerIds;
    await page.goto(`/printers/${workshop}?tab=settings&settings=cameras`);
    await collapseNavigationSidebar(page);
    await addCamera(page, "Bed", `${source}/snapshot/bed`, "bed");
    await addCamera(page, "Nozzle", `${source}/snapshot/nozzle`, "nozzle");

    let row = page.getByRole("listitem").filter({ hasText: "Nozzle" });
    await row.getByRole("button", { name: "Edit" }).click();
    const editor = page.getByRole("dialog", { name: "Edit camera" });
    await editor.getByLabel("Camera name").fill("Nozzle close-up");
    await editor.getByLabel("Primary camera").check();
    await editor.getByRole("button", { name: "Save", exact: true }).click();
    await expect(editor).toHaveCount(0);
    row = page.getByRole("listitem").filter({ hasText: "Nozzle close-up" });
    await expect(row.getByText("Primary")).toBeVisible();

    await page.goto(`/printers/${office}?tab=settings&settings=cameras`);
    await addCamera(
      page,
      "Office view",
      `${source}/${gateway ? "stream" : "snapshot"}/second`,
      "second",
      gateway,
    );

    await page.goto("/printers");
    await page.getByRole("button", { name: `View camera for ${printerNames[0]}` }).click();
    await expectFrame(page, "Nozzle close-up", "nozzle");
    await page
      .getByRole("combobox", { name: "Camera", exact: true })
      .selectOption({ label: "Bed" });
    await expectFrame(page, "Bed", "bed");
    await captureEvidence(page, "fleet-bed");
    await page.getByRole("dialog").getByRole("button", { name: "Close", exact: true }).click();

    await page.getByRole("button", { name: `View camera for ${printerNames[1]}` }).click();
    await expectFrame(page, "Office view", "second");
    if (gateway) {
      await page.getByRole("tab", { name: "Live", exact: true }).click();
      await expect
        .poll(async () =>
          page.getByRole("img", { name: "Office view camera frame" }).getAttribute("src"),
        )
        .not.toBeNull();
      const before = await page
        .getByRole("img", { name: "Office view camera frame" })
        .getAttribute("src");
      await expect
        .poll(() => page.getByRole("img", { name: "Office view camera frame" }).getAttribute("src"))
        .not.toBe(before);
      await expectFrame(page, "Office view", "second");
      await captureEvidence(page, "gateway-live");
    }

    await page.goto(`/printers/${workshop}?tab=cameras`);
    await expectFrame(page, "Nozzle close-up", "nozzle");
    await page
      .getByRole("combobox", { name: "Camera", exact: true })
      .selectOption({ label: "Bed" });
    await expectFrame(page, "Bed", "bed");
    expect((await fetch(`${source}/offline/bed`)).status).toBe(204);
    await expect(page.getByRole("status").filter({ hasText: "Camera unavailable" })).toBeVisible();
    await expect(page.getByRole("img", { name: "Bed camera frame" })).toHaveCSS(
      "filter",
      /grayscale/,
    );
    await expect(page.getByText("Stale", { exact: true })).toBeVisible();
    await captureEvidence(page, "camera-outage");

    const username = `camera-viewer-${suffix}`;
    const password = "camera-viewer-pass";
    const user = await page.request.post("/api/v1/admin/users", { data: { username, password } });
    expect(user.ok()).toBe(true);
    userId = (await user.json()).id;
    const permission = `/api/v1/printers/${workshop}/permissions/${userId}`;
    expect((await page.request.put(permission, { data: { role: "view" } })).ok()).toBe(true);
    const visitor = await authedContext(browser, await authBundleFor(username, password));
    try {
      await visitor.page.setViewportSize(DESKTOP_CHROMIUM.viewport);
      await visitor.page.goto(new URL(`/printers/${workshop}?tab=cameras`, baseURL).toString());
      await collapseNavigationSidebar(visitor.page);
      await expect(visitor.page.getByRole("heading", { name: printerNames[0] })).toBeVisible();
      await expect(visitor.page.getByRole("tab", { name: "Cameras" })).toHaveCount(0);
      expect(
        (
          await visitor.page.request.get(
            new URL(`/api/v1/printers/${workshop}/cameras`, baseURL).toString(),
          )
        ).status(),
      ).toBe(403);
      await captureEvidence(visitor.page, "printer-viewer-without-camera-grant");

      const cameraPermission = `/api/v1/printers/${workshop}/camera-permissions/${userId}`;
      expect((await page.request.put(cameraPermission, { data: { role: "view" } })).ok()).toBe(
        true,
      );
      expect((await page.request.delete(permission)).ok()).toBe(true);
      await visitor.page.reload();
      await expectFrame(visitor.page, "Nozzle close-up", "nozzle");
      await expect(visitor.page.getByRole("tab", { name: "Settings" })).toHaveCount(0);
      await captureEvidence(visitor.page, "camera-only-grant");
    } finally {
      await visitor.context.close();
    }

    await page.goto(`/printers/${workshop}?tab=settings&settings=cameras`);
    await page
      .getByRole("listitem")
      .filter({ hasText: "Bed" })
      .getByRole("button", { name: "Remove" })
      .click();
    await page
      .getByRole("dialog", { name: "Remove camera?" })
      .getByRole("button", { name: "Remove", exact: true })
      .click();
    await page.reload();
    await expect(page.getByRole("listitem").filter({ hasText: "Nozzle close-up" })).toBeVisible();
    await expect(page.getByRole("listitem").filter({ hasText: "Bed" })).toHaveCount(0);
  });
});
