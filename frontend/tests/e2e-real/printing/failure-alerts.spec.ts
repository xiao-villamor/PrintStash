/**
 * Someone connects a detector, watches a printer, and hears about a print that goes wrong.
 *
 * The printer is an emulator whose webcam draws the file it prints. The detector speaks
 * Obico's protocol but answers what the test says, because no model reads a drawing reliably.
 * Alerts stay quiet for the first five minutes of a print, so the test ages the print instead.
 */
import { execFile } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { join, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { promisify } from "node:util";
import type { PrinterFailureAlerts, PrintPhoto } from "@/lib/api/failure-alerts";
import { FRONTEND } from "../harness/prepared";
import type { Installation } from "../harness/installation";
import { expect, test as base } from "../installations/fixtures";
import { startLanContainer } from "../lan-container";
import { collapseNavigationSidebar } from "../util";
import {
  importPlate,
  job,
  OPERATOR,
  printerStatus,
  queuePlate,
  read,
  type Workshop,
} from "./workshop";

const IMAGE = "printstash-testkit:e2e";
const TOKEN = "detector-token";
const WALL = [
  "; printable_area = 0x0,220x0,220x220,0x220",
  "M83",
  "G1 X60 Y110 F6000",
  ...Array.from({ length: 80 }, (_, layer) => [
    `G0 Z${(layer + 1) * 0.5}`,
    `G1 X${layer % 2 ? 60 : 160} Y110 E4`,
  ]).flat(),
].join("\n");

type Detector = { url: string; failing: boolean; photos: number };

const test = base.extend<{ detector: Detector }, { machine: string }>({
  // oxlint-disable-next-line no-empty-pattern -- Playwright reads the fixtures it needs from this pattern.
  detector: async ({}, provide) => {
    const detector: Detector = { url: "", failing: false, photos: 0 };
    const server = createServer(async (request, response) => {
      const { pathname, searchParams } = new URL(request.url ?? "/", "http://detector");
      if (pathname === "/hc/") return response.end("ok");
      if (request.headers.authorization !== `Bearer ${TOKEN}`) return response.writeHead(401).end();
      const photo = await fetch(searchParams.get("img") ?? "");
      if (!photo.ok) return response.writeHead(400).end();
      await photo.arrayBuffer();
      detector.photos += 1;
      const detections = detector.failing ? [["failure", 0.9, [320, 240, 90, 90]]] : [];
      return response
        .writeHead(200, { "content-type": "application/json" })
        .end(JSON.stringify({ detections }));
    }).listen(0, "127.0.0.1");
    await once(server, "listening");
    const bound = server.address();
    // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
    if (!bound || typeof bound === "string") throw new Error("Missing TCP port");
    detector.url = `http://127.0.0.1:${bound.port}`;
    await provide(detector);
    server.closeAllConnections();
    await once(server.close(), "close");
  },
  machine: [
    async ({ browserName }, provide) => {
      const dockerfile = "deploy/manual-testing/emulators/Dockerfile";
      await promisify(execFile)("docker", ["build", "-q", "-f", dockerfile, "-t", IMAGE, "."], {
        cwd: resolve(FRONTEND, ".."),
      });
      const printer = await startLanContainer(
        `printstash-failure-test-${browserName}-${Date.now()}`,
        {
          command: [
            IMAGE,
            "python",
            "-m",
            "printstash_core_testkit.mock_printer",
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

function change({ dataRoot }: Installation, statement: string): void {
  const database = new DatabaseSync(join(dataRoot, "db/printstash.sqlite"));
  try {
    database.exec("PRAGMA busy_timeout = 5000");
    database.exec(statement);
  } finally {
    database.close();
  }
}

test.describe("Failure alerts", () => {
  test.skip(process.platform !== "linux", "The host must reach the private IP of a container.");

  test("tell the operator, with a photo, that a print is going wrong", async ({
    site,
    machine,
    detector,
  }, info) => {
    const installation = await site.install("workshop", OPERATOR, {
      env: { VAULT_FAILURE_DETECTOR_ALLOWED_NETWORKS: "127.0.0.0/8" },
    });
    const page = await site.signIn(installation, OPERATOR);
    await collapseNavigationSidebar(page);
    const registered = await page.request.post("/api/v1/printers", {
      data: { name: "Watched printer", provider: "moonraker", moonraker_url: machine },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const workshop: Workshop = { installation, page, printer: await registered.json() };
    const { id } = workshop.printer;
    const camera = await page.request.post(`/api/v1/printers/${id}/cameras`, {
      data: { name: "Bed", kind: "http_snapshot", url: `${machine}/snapshot.jpg` },
    });
    expect(camera.status(), await camera.text()).toBe(201);
    await expect.poll(() => printerStatus(workshop), { timeout: 30_000 }).toBe("ready");

    await page.goto("/settings?section=failure-alerts");
    await page.getByRole("button", { name: "Use my server", exact: true }).click();
    await page.getByLabel("Detector address").fill(detector.url);
    await page.getByLabel(/^Access token/).fill(TOKEN);
    await page.getByRole("button", { name: "Test", exact: true }).click();
    await expect(page.getByText("The detector works.")).toBeVisible();
    await page.screenshot({ path: info.outputPath("detector.png") });
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("Not used yet")).toBeVisible();

    await page.goto(`/printers/${id}?tab=settings`);
    const settings = page.getByRole("region", { name: "Failure alerts" });
    await settings.getByRole("switch", { name: "Watch prints for failures" }).click();
    await settings.getByRole("radio", { name: "High", exact: true }).click();
    await expect(settings.getByRole("radio", { name: "High", exact: true })).toBeChecked();

    const plate = await importPlate(page, "Watched wall", 6.8, WALL);
    const print = await queuePlate(workshop, plate);
    await expect.poll(async () => (await job(workshop, print.id)).state).toBe("printing");
    await page.goto(`/printers/${id}`);
    const work = page.getByRole("region", { name: "Current job" });
    await expect(
      work.getByText("Watching for failures. Alerts start after five minutes."),
    ).toBeVisible({ timeout: 45_000 });

    const spaghetti = await page.request.post(`${machine}/control`, {
      data: { progress: 0.6, fault: "spaghetti", fault_at: 0.3 },
    });
    expect(spaghetti.status(), await spaghetti.text()).toBe(200);
    detector.failing = true;
    change(installation, "UPDATE print_failure_watches SET watched_s = 600");

    const alert = work.getByRole("alert");
    await expect(alert.getByText("This print may be failing")).toBeVisible({ timeout: 120_000 });
    await expect(
      alert.getByRole("img", { name: "Watched printer when the alert was raised" }),
    ).toBeVisible();
    await expect(work.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
    await page.screenshot({ path: info.outputPath("alert.png") });

    await page.goto("/home");
    const attention = page.getByRole("region", { name: "Requires attention" });
    await expect(attention.getByText(/Print may be failing/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("home.png") });
    await attention.getByRole("link", { name: /Watched printer/ }).click();

    const raised = await read<PrinterFailureAlerts>(page, `printers/${id}/failure-alerts`);
    expect(raised.alert).toMatchObject({ job_id: print.id, photo_id: expect.any(Number) });
    await alert.getByRole("button", { name: "Not a failure" }).click();
    await expect(work.getByText("Watching for failures.")).toBeVisible();
    await expect(alert).toHaveCount(0);
    const { alert: open } = await read<PrinterFailureAlerts>(page, `printers/${id}/failure-alerts`);
    expect(open).toBeNull();
    expect((await job(workshop, print.id)).state).toBe("printing");

    await test.step("keep the dismissed alert with its print", async () => {
      await page.getByRole("button", { name: "Cancel print…", exact: true }).click();
      await page
        .getByRole("dialog", { name: "Cancel this print?" })
        .getByRole("button", { name: "Cancel print", exact: true })
        .click();
      await expect
        .poll(async () => (await job(workshop, print.id)).state, { timeout: 60_000 })
        .toBe("cancelled");

      await page.goto(`/printers/${id}`);
      await page.getByRole("tab", { name: /^Jobs/ }).click();
      await expect(page).toHaveURL(/tab=jobs/);
      await page.reload();
      const run = page.getByRole("complementary", { name: "Selected run" });
      await expect(run.getByText(new RegExp(`^Run #${print.id}\\b`))).toBeVisible();
      const past = run.getByRole("region", { name: "Failure alert photos" });
      await expect(past.getByRole("listitem")).toHaveCount(1);
      await expect(past.getByText(/^Marked as not a failure /)).toBeVisible();

      const photos = `printers/${id}/jobs/${print.id}/photos`;
      const suspected = (await read<PrintPhoto[]>(page, photos)).filter((photo) => photo.alert);
      expect(suspected).toEqual([
        expect.objectContaining({
          id: raised.alert?.photo_id,
          alert: expect.objectContaining({ state: "dismissed" }),
        }),
      ]);
      const original = page.waitForResponse((response) =>
        response.url().endsWith(`/api/v1/${photos}/${raised.alert?.photo_id}?size=original`),
      );
      await past.getByRole("button", { name: /^Open the photo of Failure alert of / }).click();
      const served = await original;
      expect(served.status()).toBe(200);
      expect(served.headers()["content-type"]).toMatch(/^image\//);
      const photo = page
        .getByRole("dialog", { name: /^Failure alert of / })
        .getByRole("img", { name: /^Failure alert of / });
      await expect(photo).toBeVisible();
      await expect
        .poll(() => photo.evaluate((image: HTMLImageElement) => image.naturalWidth))
        .toBeGreaterThan(0);
      await page.screenshot({ path: info.outputPath("dismissed-alert.png") });
    });
  });
});
