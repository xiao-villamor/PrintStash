/** A library must survive the loss of its server: another installation restores all of it. */
import { stop } from "../harness/installation";
import { ingestModelFixture } from "../util";
import { expect, SOURCE_ADMIN, TARGET_ADMIN, test } from "./fixtures";
import {
  createLibrary,
  downloadNewBackup,
  expectLibrary,
  restoreFromSettings,
  uploadBackup,
} from "./library";
import type { Page } from "../helpers";

const ANALYTICS = {
  VAULT_ANALYTICS_URL: "duckdb:///analytics.duckdb",
  VAULT_ANALYTICS_TELEMETRY_ENABLED: "true",
};

async function readTelemetry(page: Page, printerId: number, from: Date, to: Date) {
  const range = { from: from.toISOString(), to: to.toISOString() };
  const query = new URLSearchParams({
    printer_id: String(printerId),
    series: "nozzle",
    ...range,
  });
  const response = await page.request.get(`/api/v1/analytics/series?${query}`);
  expect(response.status()).toBe(200);
  const body: { series?: { nozzle?: { n: number[] } } } = await response.json();
  return body.series?.nozzle;
}

test.describe("restore into another installation", () => {
  test("brings back the whole Library", async ({ site }) => {
    const source = await site.install("source", SOURCE_ADMIN);
    const sourcePage = await site.signIn(source, SOURCE_ADMIN);
    const library = await createLibrary(sourcePage, "travelling-model");
    const archive = await downloadNewBackup(sourcePage);
    await stop(source.home);

    const target = await site.install("target", TARGET_ADMIN);
    const targetPage = await site.signIn(target, TARGET_ADMIN);
    await ingestModelFixture(targetPage, "replaced-model", "gcode");
    const uploaded = await uploadBackup(targetPage, archive);
    expect(uploaded.status()).toBe(201);
    await restoreFromSettings(targetPage, (await uploaded.json()).backup_id);
    await site.restart(target);

    const restored = await site.signIn(target, SOURCE_ADMIN);
    await expectLibrary(restored, library);
    await ingestModelFixture(restored, "added-after-the-restore", "gcode");
  });

  test("names the printer credential to enter again without the key", async ({ site }) => {
    const source = await site.install("source", SOURCE_ADMIN);
    const sourcePage = await site.signIn(source, SOURCE_ADMIN);
    const registered = await sourcePage.request.post("/api/v1/printers", {
      data: {
        name: "Locked printer",
        provider: "moonraker",
        moonraker_url: source.emulator,
        api_key: "printer-key",
      },
    });
    expect(registered.status()).toBe(201);
    const { id }: { id: number } = await registered.json();
    const archive = await downloadNewBackup(sourcePage);
    await stop(source.home);

    const target = await site.install("target", TARGET_ADMIN);
    const targetPage = await site.signIn(target, TARGET_ADMIN);
    const uploaded = await uploadBackup(targetPage, archive);
    expect(uploaded.status()).toBe(201);
    await restoreFromSettings(targetPage, (await uploaded.json()).backup_id);
    const lost = targetPage.getByRole("dialog", { name: "Backup restored. Enter these again" });
    await expect(lost.getByRole("listitem")).toHaveText(["Printer: Locked printer"]);
    await lost.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(targetPage.getByLabel("Username")).toBeVisible();
    await site.restart(target);

    const restored = await site.signIn(target, SOURCE_ADMIN);
    const changed = await restored.request.patch(`/api/v1/printers/${id}`, {
      data: { api_key: "printer-key" },
    });
    expect(changed.status(), await changed.text()).toBe(200);
  });

  test("ends the sessions of the installation it replaces", async ({ moved, site }) => {
    const target = await site.install("target", TARGET_ADMIN, { vault: moved.vault });
    const page = await site.signIn(target, TARGET_ADMIN);
    const cookies = await page.context().cookies(target.origin);
    const Cookie = cookies.map(({ name, value }) => `${name}=${value}`).join("; ");
    const account = async () =>
      (await fetch(`${target.origin}/api/v1/auth/me`, { headers: { Cookie } })).status;
    expect(await account()).toBe(200);

    const uploaded = await uploadBackup(page, moved.archive);
    expect(uploaded.status()).toBe(201);
    await restoreFromSettings(page, (await uploaded.json()).backup_id);

    expect(await account(), "before the restart").toBe(401);
    await site.restart(target);
    expect(await account(), "after the restart").toBe(401);
  });

  test("brings back the printer telemetry history", async ({ site }) => {
    const source = await site.install("source", SOURCE_ADMIN, { env: ANALYTICS });
    const sourcePage = await site.signIn(source, SOURCE_ADMIN);
    const registered = await sourcePage.request.post("/api/v1/printers", {
      data: { name: "Measured printer", provider: "moonraker", moonraker_url: source.emulator },
    });
    expect(registered.status()).toBe(201);
    const { id }: { id: number } = await registered.json();
    const from = new Date(Date.now() - 60_000);
    let to = from;
    await expect(async () => {
      to = new Date();
      const readings = await readTelemetry(sourcePage, id, from, to);
      expect(readings?.n.some((count) => count > 0)).toBe(true);
    }).toPass({ timeout: 45_000 });
    const measured = await readTelemetry(sourcePage, id, from, to);
    const archive = await downloadNewBackup(sourcePage);
    await stop(source.home, ["backend", "web"]);

    const target = await site.install("target", TARGET_ADMIN, { env: ANALYTICS });
    const targetPage = await site.signIn(target, TARGET_ADMIN);
    const uploaded = await uploadBackup(targetPage, archive);
    expect(uploaded.status()).toBe(201);
    await restoreFromSettings(targetPage, (await uploaded.json()).backup_id);
    await site.restart(target);

    const restored = await site.signIn(target, SOURCE_ADMIN);
    expect(await readTelemetry(restored, id, from, to)).toEqual(measured);
    const range = new URLSearchParams({ from: from.toISOString(), to: to.toISOString() });
    await restored.goto(`/printers/${id}?tab=telemetry&${range}`);
    await expect(
      restored
        .getByRole("region", { name: "Telemetry", exact: true })
        .getByRole("figure", { name: "Temperatures", exact: true }),
    ).toBeVisible();
  });
});
