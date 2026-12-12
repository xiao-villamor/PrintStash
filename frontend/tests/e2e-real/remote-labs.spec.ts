/** A mixed lab can only start a previously uploaded file after explicit confirmation. */
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { test, expect } from "./helpers";
import { connectDirectory } from "./connect-directory";
import { collapseNavigationSidebar, ingestModelFixture } from "./util";
import type { PrinterRead, PrintJobRead } from "@/types";

test.describe("Remote labs", () => {
  test("requires confirmation to start an upload on an approved printer", async ({ page }) => {
    const site = `Lab${process.pid}`;
    const modelName = `Lab coupon ${Date.now()}`;
    const socket = join(connectDirectory, `${site}.sock`);
    mkdirSync(connectDirectory, { recursive: true, mode: 0o700 });
    const backend = resolve("../backend");
    const interpreter = join(backend, ".venv/bin/python");
    const gateway = spawn(
      existsSync(interpreter) ? interpreter : "python3",
      ["-m", "tests.fakes.connect_gateway", socket],
      { cwd: backend, stdio: "inherit" },
    );
    const printers: PrinterRead[] = [];
    const settings = "/settings?section=remote-labs";
    const lab = page.getByRole("group", { name: site, exact: true });
    const starts: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url().endsWith("/start"))
        starts.push(request.url());
    });
    try {
      await expect.poll(() => existsSync(socket)).toBe(true);
      await ingestModelFixture(page, modelName, "gcode");
      await page.goto(settings);
      await collapseNavigationSidebar(page);
      await lab.getByRole("button", { name: "Create invitation" }).click();
      await lab.getByRole("button", { name: "Verify fingerprint" }).click();
      const confirmation = page.getByRole("dialog", { name: `Approve ${site}?` });
      await expect(confirmation).toContainText("a".repeat(64));
      await confirmation.getByRole("button", { name: "Approve lab" }).click();
      await expect(lab.getByText("Connected", { exact: true })).toBeVisible();
      for (const name of ["Moon", "Bambu"]) {
        const row = lab.locator(".settings-preference-row").filter({ hasText: `${site} ${name}` });
        const added = page.waitForResponse((response) =>
          response.url().endsWith(`/connect/sites/${site}/bind`),
        );
        await row.getByRole("button", { name: "Add printer" }).click();
        const response = await added;
        expect(response.status(), await response.text()).toBe(201);
        printers.push(await response.json());
        await expect(row.getByRole("link", { name: "Open printer" })).toBeVisible();
      }
      await page.reload();
      await expect(lab.getByRole("link", { name: "Open printer" })).toHaveCount(2);
      expect(printers.map((printer) => printer.provider)).toEqual(["moonraker", "bambu_lan"]);
      await page.goto("/printers");
      for (const printer of printers)
        await expect(page.getByRole("link", { name: printer.name, exact: true })).toBeVisible();
      const target = printers[0];
      const api = `/api/v1/printers/${target.id}`;
      await page.getByRole("link", { name: target.name, exact: true }).click();
      await expect(page.getByRole("button", { name: "Add to queue" })).toHaveCount(0);
      await page.getByRole("tab", { name: "Files", exact: true }).click();
      await page.getByRole("button", { name: "Upload from library" }).click();
      await page.getByRole("button", { name: "Revision", exact: true }).click();
      await page.getByRole("textbox", { name: "Search models" }).fill(modelName);
      await page.getByRole("button", { name: modelName, exact: true }).click();
      await page.getByRole("button", { name: /Revision 1/ }).click();
      const sent = page.waitForResponse((response) => response.url().endsWith(`${api}/send`));
      await page.getByRole("button", { name: "Upload file", exact: true }).click();
      const uploaded = await sent;
      expect(uploaded.ok(), await uploaded.text()).toBe(true);
      expect(uploaded.request().postDataJSON().start_print).toBe(false);
      const receipt: PrintJobRead = await uploaded.json();
      await page.reload();
      await expect(page.getByRole("button", { name: "Sync printer files" })).toHaveCount(0);
      await page.getByRole("button", { name: "Start", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Start printer file" });
      await expect(dialog).toContainText(receipt.remote_filename);
      await expect(dialog).toContainText(target.name);
      expect(starts).toHaveLength(0);
      const started = page.waitForResponse((response) => response.url().endsWith(`${api}/start`));
      await dialog.getByRole("button", { name: "Start", exact: true }).click();
      const result = await started;
      expect(result.ok(), await result.text()).toBe(true);
      expect(starts).toHaveLength(1);
      const job: PrintJobRead = await result.json();
      expect(job.id).not.toBe(receipt.id);
      await page.goto(settings);
      await lab.getByRole("button", { name: `More actions for ${site}` }).click();
      await page.getByRole("menuitem", { name: "Revoke" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Revoke" }).click();
      await expect(lab.getByText("Revoked", { exact: true })).toBeVisible();
      await page.reload();
      await expect(lab.getByText("Revoked", { exact: true })).toBeVisible();
      await expect(lab.getByRole("link", { name: "Open printer" })).toHaveCount(0);
    } finally {
      gateway.kill();
      rmSync(socket, { force: true });
      for (const printer of printers) await page.request.delete(`/api/v1/printers/${printer.id}`);
    }
  });
});
