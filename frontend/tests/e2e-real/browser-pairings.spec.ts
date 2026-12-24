/** Pairing and competing browser-name edits use the real account-scoped API. */
import type { Page } from "@playwright/test";
import { test, expect } from "./helpers";
import type { BrowserDeviceRead, BrowserPairingCreateRead } from "../../src/types/browser-pairings";
const API = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}`;

/** The row of a browser that holds an access to this library. */
const browserRow = (page: Page, name: string) =>
  page
    .getByRole("list", { name: "Connected browsers", exact: true })
    .getByRole("listitem")
    .filter({ has: page.getByText(name, { exact: true }) });

async function chooseBrowserAction(page: Page, name: string, action: "Rename" | "Disconnect") {
  await page.getByRole("button", { name: `More actions for ${name}`, exact: true }).click();
  await page.getByRole("menuitem", { name: action, exact: true }).click();
}

test.describe("Connected browser settings", () => {
  test("detects competing edits in real browsers", async ({ page, context, browser }) => {
    const name = `paired-${Date.now()}`;
    const second = await context.newPage();
    const extension = await browser.newContext();
    let device: BrowserDeviceRead | null = null;
    try {
      // The UI issues a temporary code; a browser without an account session claims it.
      await page.goto("/settings?section=imports");
      const issued = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/browser-pairings") &&
          response.request().method() === "POST",
      );
      await page
        .getByRole("button", { name: /^(?:Use a pairing code|Connect a browser)$/ })
        .click();
      const pairing: BrowserPairingCreateRead = await (await issued).json();
      await expect(page.getByText(pairing.code, { exact: true })).toBeVisible();
      const claimed = await extension.request.post(`${API}/api/v1/browser-pairings/claim`, {
        data: { code: pairing.code, name },
      });
      expect(claimed.ok()).toBe(true);
      const claim: { credential: string; device: BrowserDeviceRead } = await claimed.json();
      device = claim.device;
      expect(claim.credential.length).toBeGreaterThan(0);
      const listing = await page.request.get(`${API}/api/v1/browser-pairings`);
      expect(await listing.text()).not.toContain(claim.credential);

      // The dialog sees the browser arrive and closes by itself.
      await expect(page.getByRole("dialog", { name: "Connect another browser" })).toHaveCount(0);
      await expect(browserRow(page, name)).toBeVisible();

      // Both editors type from one version before the first confirmation.
      await second.goto("/settings?section=imports");
      await chooseBrowserAction(page, name, "Rename");
      await chooseBrowserAction(second, name, "Rename");
      const firstInput = page.getByRole("textbox", { name: `Browser name for ${name}` });
      const secondInput = second.getByRole("textbox", { name: `Browser name for ${name}` });
      await firstInput.fill(`${name}-winner`);
      await secondInput.fill(`${name}-revised`);
      const path = `/api/v1/browser-pairings/${device.id}`;
      const accepted = page.waitForResponse(
        (response) => response.url().endsWith(path) && response.request().method() === "PATCH",
      );
      await page.getByRole("button", { name: "Save browser name", exact: true }).click();
      expect((await accepted).status()).toBe(200);
      const conflict = second.waitForResponse(
        (response) => response.url().endsWith(path) && response.request().method() === "PATCH",
      );
      await second.getByRole("button", { name: "Save browser name", exact: true }).click();
      expect((await conflict).status()).toBe(412);
      await expect(secondInput).toHaveValue(`${name}-revised`);
      await expect(
        second.getByRole("button", { name: "Save browser name", exact: true }),
      ).toBeDisabled();
      await second.getByRole("button", { name: "Review current values" }).click();
      await expect(second.getByText(`Current browser name: ${name}-winner`)).toBeVisible();
      const revised = second.waitForResponse(
        (response) => response.url().endsWith(path) && response.request().method() === "PATCH",
      );
      await second.getByRole("button", { name: "Save revised changes" }).click();
      expect((await revised).status()).toBe(200);
      await expect(browserRow(second, `${name}-revised`)).toBeVisible();
      const persisted: BrowserDeviceRead[] = await (
        await page.request.get(`${API}/api/v1/browser-pairings`)
      ).json();
      expect(persisted.find((row) => row.id === device?.id)?.name).toBe(`${name}-revised`);

      // Revocation still requires confirmation and reconciles the server record.
      await chooseBrowserAction(second, `${name}-revised`, "Disconnect");
      await second
        .getByRole("dialog", { name: `Disconnect ${name}-revised?`, exact: true })
        .getByRole("button", { name: "Disconnect", exact: true })
        .click();
      await expect(browserRow(second, `${name}-revised`)).toHaveCount(0);
    } finally {
      if (device) await page.request.delete(`${API}/api/v1/browser-pairings/${device.id}`);
      await second.close();
      await extension.close();
    }
  });
});
