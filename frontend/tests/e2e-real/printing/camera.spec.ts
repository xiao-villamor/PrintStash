/** An operator watches, through the printer's own webcam, the file that PrintStash sent. */
import { execFile } from "node:child_process";
import { resolve } from "node:path";
import { promisify } from "node:util";
import type { Locator } from "@playwright/test";
import { FRONTEND } from "../harness/prepared";
import { expect, test as base } from "../installations/fixtures";
import { startLanContainer } from "../lan-container";
import { collapseNavigationSidebar } from "../util";
import { importPlate, job, OPERATOR, printerStatus, queuePlate, type Workshop } from "./workshop";

const IMAGE = "printstash-testkit:e2e";
const REPOSITORY = resolve(FRONTEND, "..");

/** A square tower. Its orange filament is the only strong colour in the picture. */
const TOWER = [
  "; printable_area = 0x0,220x0,220x220,0x220",
  "M83",
  "G1 X85 Y85 F6000",
  ...Array.from({ length: 80 }, (_, layer) => [
    `G0 Z${(layer + 1) * 0.5}`,
    ...["X135 Y85", "X135 Y135", "X85 Y135", "X85 Y85"].map((corner) => `G1 ${corner} E2`),
  ]).flat(),
].join("\n");

const test = base.extend<Record<never, never>, { machine: string }>({
  machine: [
    async ({ browserName }, provide) => {
      const dockerfile = "deploy/manual-testing/emulators/Dockerfile";
      await promisify(execFile)("docker", ["build", "-q", "-f", dockerfile, "-t", IMAGE, "."], {
        cwd: REPOSITORY,
      });
      const emulator = "printstash_core_testkit.mock_printer";
      const printer = await startLanContainer(
        `printstash-printer-test-${browserName}-${Date.now()}`,
        {
          command: [
            IMAGE,
            "python",
            "-m",
            emulator,
            "--host=0.0.0.0",
            "--port=7125",
            "--camera",
            "--no-native-spoolman",
            "--print-seconds=600",
          ],
        },
        { port: 7125, health: "/printer/info", status: 200 },
      );
      try {
        await provide(printer.url);
      } finally {
        await printer.stop();
      }
    },
    { scope: "worker", timeout: 300_000 },
  ],
});

/** How many pixels of the frame on screen have the colour of the filament. */
function filament(frame: Locator): Promise<number> {
  return frame.evaluate(async (image: HTMLImageElement) => {
    await image.decode();
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [640, 360];
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Cannot read camera frame");
    context.drawImage(image, 0, 0, 640, 360);
    const { data } = context.getImageData(0, 0, 640, 360);
    let found = 0;
    for (let i = 0; i < data.length; i += 4)
      if (data[i] > 70 && data[i] > data[i + 1] * 1.5 && data[i + 1] > data[i + 2] * 1.5) found++;
    return found;
  });
}

test.describe("The camera of a printer that prints", () => {
  test.skip(process.platform !== "linux", "The host must reach the private IP of a container.");

  test("shows the plate growing on the bed until it is done", async ({ site, machine }, info) => {
    const installation = await site.install("workshop", OPERATOR);
    const page = await site.signIn(installation, OPERATOR);
    await collapseNavigationSidebar(page);
    const registered = await page.request.post("/api/v1/printers", {
      data: { name: "Watched printer", provider: "moonraker", moonraker_url: machine },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const workshop: Workshop = { installation, page, printer: await registered.json() };
    await expect.poll(() => printerStatus(workshop), { timeout: 30_000 }).toBe("ready");
    const { id } = workshop.printer;

    await page.goto(`/printers/${id}?tab=settings&settings=cameras`);
    await page.getByRole("button", { name: "Add camera", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Add camera" });
    await dialog.getByLabel("Camera name").fill("Bed");
    await dialog.getByRole("radio", { name: "Moonraker webcam" }).check();
    await dialog.getByLabel("Advertised webcam").selectOption({ label: "Emulated camera" });
    await dialog.getByRole("button", { name: "Test camera" }).click();
    const frame = page.getByRole("img", { name: "Bed camera frame" });
    await expect.poll(() => filament(frame)).toBe(0);
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog).toHaveCount(0);

    const plate = await importPlate(page, "Watched tower", 6.8, TOWER);
    const print = await queuePlate(workshop, plate);
    await expect.poll(async () => (await job(workshop, print.id)).state).toBe("printing");

    const control = async (change: Record<string, number | boolean>) => {
      const response = await page.request.post(`${machine}/control`, { data: change });
      expect(response.status(), await response.text()).toBe(200);
      return response.json();
    };
    expect(await control({ playing: false, progress: 0.2 })).toMatchObject({ segments: 320 });
    await page.goto(`/printers/${id}?tab=cameras`);
    await expect.poll(() => filament(frame)).toBeGreaterThan(200);
    const early = await filament(frame);
    await page.screenshot({ path: info.outputPath("early.png") });

    await control({ progress: 0.9 });
    await expect.poll(() => filament(frame)).toBeGreaterThan(early * 1.5);
    await page.screenshot({ path: info.outputPath("late.png") });

    await control({ playing: true, progress: 1 });
    await expect.poll(async () => (await job(workshop, print.id)).state).toBe("completed");
    await expect.poll(() => filament(frame)).toBeGreaterThan(early * 1.5);
    await page.screenshot({ path: info.outputPath("done.png") });
  });
});
