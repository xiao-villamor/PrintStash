/** A native LAN monitor follows an external print after a move without offering printer commands. */
import type { Locator, Page } from "@playwright/test";
import { expect } from "../installations/fixtures";
import { test, type Device, type Endpoint, type Monitor } from "./native-emulators";

const monitors = [
  {
    label: "Flashforge",
    device: "flashforge",
    name: "Workshop 5M",
    model: "Flashforge Adventurer 5M",
    file: "cube.3mf",
    fleetProgress: "25%",
    progress: "25%",
    layers: "10 / 40",
    minutes: "2m",
    nozzle: "218.5 °C",
  },
  {
    label: "Creality LAN",
    device: "creality",
    name: "Workshop K1C",
    model: "Creality K1C",
    file: "demo0.gcode",
    fleetProgress: "99%",
    progress: "99%",
    layers: "31 / 33",
    minutes: "2m",
    nozzle: "255 °C",
  },
  {
    label: "Duet 3 SBC",
    device: "duet",
    name: "Workshop Duet",
    model: "Duet 3 MB6HC",
    file: "cube.gcode",
    fleetProgress: "25%",
    progress: "25%",
    layers: "10 / 40",
    minutes: "2m",
    nozzle: "218.5 °C",
  },
  {
    label: "UltiMaker",
    device: "ultimaker",
    name: "Workshop S5",
    model: "UltiMaker S5",
    file: "demo.gcode",
    fleetProgress: "25%",
    progress: "25.2%",
    layers: null,
    minutes: null,
    nozzle: "22.8 °C",
  },
  {
    label: "Raise3D",
    device: "raise3d",
    name: "Workshop Pro2",
    model: "Raise3D Pro2",
    file: "demo.gcode",
    fleetProgress: "1%",
    progress: "1.1%",
    layers: "6 / 43",
    minutes: "55m",
    nozzle: "276 °C",
  },
] as const;

async function selectModel(page: Page, device: Device, model: string) {
  await page.getByRole("button", { name: "Choose printer model" }).click();
  const picker = page.getByRole("dialog", { name: "Choose printer model" });
  if (device === "duet" || device === "raise3d") {
    await picker.getByRole("button", { name: "Use custom model" }).click();
    const custom = page.getByRole("dialog", { name: "Custom printer model" });
    await custom.getByLabel("Model", { exact: true }).fill(model);
    await custom.getByRole("button", { name: "Use this model" }).click();
  } else {
    await picker.getByLabel("Search manufacturer / model").fill(model);
    await picker.getByRole("button", { name: model, exact: true }).click();
  }
}

async function connect(setup: Locator, device: Device, url: string) {
  switch (device) {
    case "flashforge":
      await setup.getByLabel("Flashforge URL").fill(url);
      await setup.getByLabel("Printer serial").fill("TEST-5M");
      await setup.getByLabel("Check code").fill("test-code");
      return;
    case "ultimaker":
      await setup.getByLabel("UltiMaker URL").fill(url);
      await expect(setup.locator('input[type="password"]')).toHaveCount(0);
      return;
    case "raise3d":
      await setup.getByLabel("Raise3D URL").fill(url);
      await setup.getByLabel("Raise3D password").fill("test-password");
      return;
    case "creality":
      await setup.getByLabel("Creality URL").fill(url);
      await expect(setup.locator('input[type="password"]')).toHaveCount(0);
      return;
    case "duet":
      await setup.getByLabel("Duet URL").fill(url);
      await setup.getByLabel("Duet password").fill("test-password");
      return;
  }
}

async function checkConnection(page: Page, device: Device, url: string) {
  await expect(page.getByLabel("URL", { exact: true })).toHaveValue(url);
  if (device === "flashforge") {
    await expect(page.getByLabel("Printer serial")).toHaveValue("TEST-5M");
    await expect(page.getByLabel("Check code")).toHaveValue("");
  } else if (device === "raise3d") {
    await expect(page.getByLabel("Raise3D password")).toHaveValue("");
  } else if (device === "duet") {
    await expect(page.getByLabel("Duet password")).toHaveValue("");
  } else {
    await expect(page.getByLabel(/API key|access code|password/i)).toHaveCount(0);
  }
}

async function moveMonitor({ page, startDevice }: Monitor, device: Device, original: Endpoint) {
  const replacement = await startDevice(device);
  await page.getByLabel("URL", { exact: true }).fill(replacement.url);
  if (device === "duet") {
    await page.getByRole("switch", { name: "Remove saved password" }).click();
    await expect(page.getByLabel("Duet password")).toBeDisabled();
  }
  await page.getByRole("button", { name: "Save changes", exact: true }).click();
  await expect(page.getByText("Printer settings saved", { exact: true })).toBeVisible();
  await original.stop();
  await page.reload();
  await checkConnection(page, device, replacement.url);
  if (device === "duet") {
    await expect(page.getByLabel("Duet password")).toHaveAttribute("placeholder", "Not configured");
    await expect(page.getByRole("switch", { name: "Remove saved password" })).toHaveCount(0);
  }
  return replacement;
}

async function checkLiveUpdate(page: Page, device: Device, { origin }: Endpoint) {
  const job = page.getByRole("region", { name: "Current job" });
  switch (device) {
    case "flashforge":
    case "duet":
    case "raise3d":
    case "ultimaker":
      expect((await fetch(`${origin}/emulator/state?status=paused`, { method: "POST" })).ok).toBe(
        true,
      );
      await expect(job.getByText(/^paused$/i)).toBeVisible();
      await expect(page.getByRole("paragraph").getByText(/^paused$/i)).toBeVisible();
      await expect(job.getByRole("button", { name: "Resume" })).toHaveCount(0);
      return;
    case "creality":
      await expect(
        page.getByRole("region", { name: "Machine" }).getByText("34 °C", { exact: true }),
      ).toBeVisible();
      expect((await fetch(`${origin}/emulator/advance`, { method: "POST" })).ok).toBe(true);
      await expect(job.getByText("32 / 33", { exact: true })).toBeVisible();
      expect(await (await fetch(`${origin}/health`)).json()).toMatchObject({ commands: 0 });
      return;
  }
}

async function checkRecordedPrint(page: Page, device: Device, { origin }: Endpoint, file: string) {
  if (device === "creality") {
    for (let frame = 2; frame <= 5; frame++) {
      expect((await fetch(`${origin}/emulator/advance`, { method: "POST" })).ok).toBe(true);
    }
    expect(await (await fetch(`${origin}/health`)).json()).toMatchObject({ commands: 0, frame: 5 });
  } else {
    const status = device === "ultimaker" ? "finished" : "completed";
    expect((await fetch(`${origin}/emulator/state?status=${status}`, { method: "POST" })).ok).toBe(
      true,
    );
  }
  await expect(page.getByRole("paragraph").getByText(/^ready$/i)).toBeVisible();
  await page.goto("/statistics");
  await page.getByRole("tab", { name: "Printer history" }).click();
  const jobs = page.getByRole("table", { name: "Print jobs" });
  const printed = jobs.getByRole("row").filter({ hasText: file });
  await expect(printed).toHaveCount(1);
  await expect(printed.getByText("Completed", { exact: true })).toBeVisible();
}

test.describe("Recorded telemetry", () => {
  test.use({ recordTelemetry: true });

  test("reads a Duet speed override from recorded telemetry", async ({ monitor }, info) => {
    const { page, startDevice } = monitor;
    const endpoint = await startDevice("duet");
    const from = new Date(Date.now() - 15000).toISOString();
    const registration = await page.request.post("/api/v1/printers", {
      data: { name: "Workshop Duet", provider: "duet", duet_url: endpoint.url },
    });
    expect(registration.status(), await registration.text()).toBe(201);
    const { id }: { id: number } = await registration.json();
    let to = from;
    await expect(async () => {
      to = new Date().toISOString();
      const range = new URLSearchParams({ printer_id: String(id), series: "speed,fan", from, to });
      const response = await page.request.get(`/api/v1/analytics/series?${range}`);
      expect(response.status()).toBe(200);
      const saved = await response.json();
      expect(
        saved.series.speed.last.filter((value: number | null) => value === 125).length,
      ).toBeGreaterThanOrEqual(2);
      expect(saved.series.fan.last).toContain(50);
    }).toPass({ timeout: 60000 });

    await page.goto(`/printers/${id}?tab=telemetry&${new URLSearchParams({ from, to })}`);
    const graph = page.getByRole("figure", { name: /Fan.*Print speed override/ });
    await expect(graph.locator("figcaption")).toContainText("50%");
    await expect(graph.locator("figcaption")).toContainText("125%");
    await page.screenshot({ path: info.outputPath("recorded.png") });
    await page.getByRole("button", { name: "View data table" }).click();
    const table = page.getByRole("table", { name: "Telemetry data" });
    await expect(
      table.getByRole("columnheader", { name: "Print speed override (%)" }),
    ).toBeVisible();
    await expect(table.getByRole("cell", { name: "125", exact: true }).first()).toBeVisible();
  });
});

test.describe("Native LAN monitors", () => {
  for (const {
    label,
    device,
    name,
    model,
    file,
    fleetProgress,
    progress,
    layers,
    minutes,
    nozzle,
  } of monitors) {
    test(`monitors a ${label} print across a connection change`, async ({ monitor }, info) => {
      const { page, startDevice } = monitor;
      const original = await startDevice(device === "duet" ? "protected_duet" : device);
      const link = page.getByRole("link", { name, exact: true });
      const card = page.getByRole("article").filter({ has: link });
      const job = page.getByRole("region", { name: "Current job" });

      await test.step("Add the monitor through Fleet", async () => {
        await page.goto("/printers");
        await page.getByRole("button", { name: "Add printer", exact: true }).click();
        const setup = page.getByRole("dialog", { name: "Add printer", exact: true });
        await setup.getByLabel("Printer name", { exact: true }).fill(name);
        await setup.getByLabel("Integration").selectOption({ label });
        await selectModel(page, device, model);
        await connect(setup, device, original.url);
        const created = page.waitForResponse(
          (response) =>
            response.url().endsWith("/api/v1/printers") && response.request().method() === "POST",
        );
        await setup.getByRole("button", { name: "Add printer" }).click();

        const response = await created;
        expect(response.status(), await response.text()).toBe(201);
        expect((await response.json()).model_name).toBe(model);
        await expect(setup).toHaveCount(0);
        await expect(card).toContainText(`${label} · Read-only`);
        await expect(card).toContainText(original.url);
        if (device === "raise3d") {
          const saved = await response.json();
          expect(saved.has_raise3d_password).toBe(true);
          expect(saved).not.toHaveProperty("raise3d_password");
          expect(JSON.stringify(saved)).not.toContain("test-password");
        }
        await expect(card.getByText(file, { exact: true })).toBeVisible();
        await expect(card.getByText(fleetProgress, { exact: true })).toBeVisible();
      });

      await test.step("Read the active print without command controls", async () => {
        await link.click();
        await expect(page.getByRole("region", { name: "Machine" })).toContainText(model);

        await expect(job.getByText(file, { exact: true })).toBeVisible();
        await expect(job.getByText(progress, { exact: true })).toBeVisible();
        if (layers) await expect(job.getByText(layers, { exact: true })).toBeVisible();
        else await expect(job.getByText(/^\d+ \/ \d+$/)).toHaveCount(0);
        if (minutes) await expect(job.getByText(minutes, { exact: true })).toBeVisible();
        else await expect(job.getByText("Time remaining", { exact: true })).toHaveCount(0);
        await expect(
          page.getByRole("figure", { name: "Heater history" }).getByText(nozzle, { exact: true }),
        ).toBeVisible();
        await expect(
          page.getByRole("button", {
            name: /^(Pause|Resume|Cancel|Emergency stop|Add to queue|Browse files)$/,
          }),
        ).toHaveCount(0);
        await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
        await page.screenshot({ path: info.outputPath("printing.png"), animations: "disabled" });
      });

      await test.step("Keep service records independent of dispatch", async () => {
        await page.getByRole("tab", { name: "Materials & maintenance" }).click();
        const service = page.getByRole("region", { name: "Routing & service" });
        await expect(service.getByText("Read-only", { exact: true })).toBeVisible();
        await expect(service.getByRole("button", { name: "Set default" })).toHaveCount(0);
        await expect(service.getByRole("button", { name: "Stop new jobs" })).toHaveCount(0);
      });

      const moved = await test.step("Move the connection to a new endpoint", async () => {
        await page.getByRole("tab", { name: "Settings", exact: true }).click();
        await checkConnection(page, device, original.url);
        await expect(page.getByRole("button", { name: "Scheduling & release" })).toHaveCount(0);

        const replacement = await moveMonitor(monitor, device, original);
        await page.getByRole("tab", { name: "Status", exact: true }).click();
        if (layers) await expect(job.getByText(layers, { exact: true })).toBeVisible();
        else await expect(job.getByText(/^\d+ \/ \d+$/)).toHaveCount(0);
        await checkLiveUpdate(page, device, replacement);
        await page.screenshot({ path: info.outputPath("monitor.png"), animations: "disabled" });
        return replacement;
      });

      await test.step("Count the completed print once in Statistics", async () => {
        await checkRecordedPrint(page, device, moved, file);
        await page.screenshot({ path: info.outputPath("statistics.png") });
      });

      await test.step("Keep a monitor-only fleet out of dispatch", async () => {
        await page.goto("/printers?tab=queue");

        await expect(page.getByRole("region", { name: "Queued print jobs" })).toBeVisible();
        await expect(page.getByRole("button", { name: "Add to queue" })).toHaveCount(0);
      });
    });
  }
});
