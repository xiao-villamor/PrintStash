/**
 * Public share links, and what they do and do not allow.
 *
 * A share link is the only unauthenticated way into the library, so the two things that
 * matter are that view-only really cannot download, and that revoking one **breaks the
 * page immediately**. A revoked link that keeps working is the failure that cannot be
 * undone after the fact.
 */
import { PIXEL_9 } from "../playwright-mobile";
import { test, expect } from "./helpers";
import {
  openModelPage,
  clickModelAction,
  gcodeFor,
  ingestModelFixture,
  uploadGcodeModel,
  uploadModel,
} from "./util";

async function openShareDialog(page: import("@playwright/test").Page, name: string) {
  await page.goto("/"); // may be coming back from a public /share page
  await openModelPage(page, name);
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await clickModelAction(page, "Share");
  await expect(page.getByRole("dialog")).toBeVisible();
}

// Read the freshly-minted link URL out of the dialog's read-only field.
async function createLinkAndGetUrl(page: import("@playwright/test").Page): Promise<string> {
  await page.getByRole("button", { name: "Create link" }).click();
  const tokenField = page.getByRole("dialog").locator("input[readonly]");
  await expect(tokenField).toBeVisible();
  return tokenField.inputValue();
}

test.describe("share links", () => {
  test("keeps shared preview controls clear of long filenames on touch screens", async ({
    page,
    browser,
  }) => {
    const name = `workbench-device-mount-extra-long-arm-${Date.now()}`;
    await uploadModel(page, name, {
      mesh: true,
      gcodeFile: {
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(`${gcodeFor(name)}\nG1 X10 Y10 E1\nG1 Z0.4\nG1 X20 Y10 E2`),
      },
    });
    await openShareDialog(page, name);
    await page.getByRole("switch", { name: "Allow file download" }).click();
    const url = await createLinkAndGetUrl(page);
    const visitor = await browser.newPage(PIXEL_9);
    try {
      await visitor.goto(url);
      const title = visitor.getByRole("heading", { name, exact: true });
      await expect(title).toBeVisible();
      expect(await visitor.evaluate(() => document.documentElement.scrollWidth)).toBe(
        PIXEL_9.viewport.width,
      );
      expect(await title.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      const rotate = visitor.getByRole("button", { name: "Rotate preview" });
      await rotate.tap();
      await visitor.getByRole("button", { name: "Done", exact: true }).tap();
      const wire = visitor.getByRole("button", { name: /^wire$/i });
      await wire.tap();
      await expect(wire).toHaveAttribute("aria-pressed", "true");
      await visitor.getByRole("button", { name: /^fit$/i }).tap();
      await visitor.getByRole("button", { name: "G-code", exact: true }).tap();
      await visitor.setViewportSize({ width: 768, height: 1024 });
      await visitor.getByRole("tab", { name: "View", exact: true }).tap();
      await visitor.getByRole("tab", { name: "Layers", exact: true }).tap();
      await visitor.getByRole("button", { name: "Previous layer" }).tap();
      await expect(visitor.getByRole("spinbutton", { name: "Layer number" })).toHaveValue("1");
    } finally {
      await visitor.close();
    }
  });

  test("keeps anonymous share access separate from the private library", async ({
    page,
    browser,
  }) => {
    const name = `e2e-anonymous-share-${Date.now()}`;
    await uploadGcodeModel(page, name);
    await openShareDialog(page, name);
    const url = await createLinkAndGetUrl(page);
    const guest = await browser.newContext();
    try {
      const visitor = await guest.newPage();
      await visitor.goto(url);
      await expect(visitor.getByRole("heading", { name, exact: true })).toBeVisible();
      await visitor.goto(new URL("/", url).href);
      await expect(visitor).toHaveURL(/\/login/);
      await expect(visitor.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
      await expect(visitor.getByRole("heading", { name, exact: true })).toHaveCount(0);
      const denied = await guest.request.get(new URL("/api/v1/models", url).href);
      expect(denied.status()).toBe(401);
      expect(await denied.text()).not.toContain(name);
    } finally {
      await guest.close();
    }
  });

  test("view-only vs downloadable public share links", async ({ page }) => {
    const name = `e2e-lnk-${Date.now()}`;
    await ingestModelFixture(page, name, "gcode");
    await openShareDialog(page, name);

    // Default link is view-only.
    const viewOnlyUrl = await createLinkAndGetUrl(page);

    await page.goto(viewOnlyUrl);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await expect(page.getByText("Downloads are disabled for this link — view only.")).toBeVisible();
    await expect(page.getByRole("link", { name: /download/i })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "G-code" })).toBeDisabled();

    // Now a downloadable link.
    await openShareDialog(page, name);
    const allowDownload = page.getByRole("switch", { name: "Allow file download" });
    await allowDownload.click();
    await expect(allowDownload).toBeChecked();
    const downloadUrl = await createLinkAndGetUrl(page);

    await page.goto(downloadUrl);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await expect(page.getByRole("link", { name: /download/i }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "G-code" })).toBeEnabled();
  });

  test("opens a working capability after a denied token without private credentials", async ({
    page,
  }) => {
    const name = `e2e-public-scope-${Date.now()}`;
    await uploadGcodeModel(page, name);
    await openShareDialog(page, name);
    const url = await createLinkAndGetUrl(page);
    const publicRequests: Array<Promise<Record<string, string>>> = [];
    page.on("request", (request) => {
      if (request.url().includes("/api/v1/share/")) publicRequests.push(request.allHeaders());
    });
    await page.goto("/share/e2e-unissued-token");
    await expect(page.getByText("This share link is invalid, expired, or revoked.")).toBeVisible();
    // Browser-history navigation stays in the mounted public route, exercising token replacement.
    await page.evaluate((target) => {
      window.history.pushState({}, "", target);
      window.dispatchEvent(new PopStateEvent("popstate"));
    }, new URL(url).pathname);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await expect(page.getByText("This share link is invalid, expired, or revoked.")).toHaveCount(0);
    await expect(page).toHaveTitle(new RegExp(name));
    await expect(page.getByRole("link", { name: /download/i })).toHaveCount(0);
    expect(publicRequests.length).toBeGreaterThanOrEqual(2);
    for (const headers of await Promise.all(publicRequests)) {
      expect(headers.cookie).toBeUndefined();
      expect(headers.authorization).toBeUndefined();
    }
  });

  test(
    "removes the copy control when the new link is revoked",
    { tag: "@pr-smoke" },
    async ({ page, browser }) => {
      const name = `e2e-revoke-new-${Date.now()}`;
      await ingestModelFixture(page, name, "gcode");
      await openShareDialog(page, name);
      const dialog = page.getByRole("dialog");
      const url = await createLinkAndGetUrl(page);
      const copy = dialog.getByRole("button", { name: "Copy link" });
      await expect(copy).toBeVisible();
      const visitor = await browser.newPage({ viewport: page.viewportSize() });
      try {
        await visitor.goto(url);
        await expect(visitor.getByRole("heading", { name, exact: true })).toBeVisible();
      } finally {
        await visitor.close();
      }
      const receipt = page.waitForResponse(
        (response) =>
          response.request().method() === "DELETE" &&
          /^\/api\/v1\/shares\/\d+$/.test(new URL(response.url()).pathname),
      );
      await dialog.getByRole("button", { name: "Revoke" }).click();
      const response = await receipt;
      expect(response.status()).toBe(200);
      expect(await response.json()).toMatchObject({
        is_active: false,
        revoked_at: expect.any(String),
      });
      await expect(dialog.getByText("No share links yet.")).toBeVisible();
      await expect(dialog.getByRole("textbox", { name: "New link (copy it now)" })).toHaveCount(0);
      await expect(copy).toHaveCount(0);
      await page.goto(url);
      await expect(
        page.getByText("This share link is invalid, expired, or revoked."),
      ).toBeVisible();
    },
  );

  test("revokes an older link from the next page", { tag: "@pr-smoke" }, async ({ page }) => {
    const name = `e2e-older-link-${Date.now()}`;
    await ingestModelFixture(page, name, "gcode");
    const listing = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        /^\/api\/v1\/models\/\d+\/shares$/.test(new URL(response.url()).pathname),
    );
    await openShareDialog(page, name);
    const path = new URL((await listing).url()).pathname;
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("No share links yet.")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toHaveCount(0);

    const oldest = await page.request.post(path, { data: { allow_download: true } });
    expect(oldest.ok()).toBe(true);
    const { id } = await oldest.json();
    for (let i = 0; i < 20; i++) {
      const newer = await page.request.post(path, { data: { allow_download: false } });
      expect(newer.ok()).toBe(true);
    }

    await clickModelAction(page, "Share");
    const more = dialog.getByRole("button", { name: "Load more" });
    const revoke = dialog.getByRole("button", { name: "Revoke" });
    await expect(revoke).toHaveCount(20);
    await expect(dialog.getByText("Active · downloadable")).toHaveCount(0);
    await more.click();
    await expect(dialog.getByText("Active · downloadable")).toBeVisible();
    await expect(revoke).toHaveCount(21);
    await expect(more).toHaveCount(0);
    const deletion = page.waitForResponse(
      (response) =>
        response.request().method() === "DELETE" &&
        new URL(response.url()).pathname === `/api/v1/shares/${id}`,
    );
    await revoke.last().click();
    expect((await deletion).status()).toBe(200);
    await expect(revoke).toHaveCount(20);
    await expect(more).toHaveCount(0);
    await page.reload();
    await clickModelAction(page, "Share");
    await expect(revoke).toHaveCount(20);
    await expect(dialog.getByText("Active · downloadable")).toHaveCount(0);
    await expect(more).toHaveCount(0);
  });

  test(
    "recovers the management list after a connection loss",
    { tag: "@pr-smoke" },
    async ({ page }) => {
      const name = `e2e-list-recovery-${Date.now()}`;
      await ingestModelFixture(page, name, "gcode");
      await openShareDialog(page, name);
      const dialog = page.getByRole("dialog");
      const url = await createLinkAndGetUrl(page);
      await expect(dialog.getByRole("button", { name: "Revoke" })).toBeVisible();
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toHaveCount(0);

      await page.context().setOffline(true);
      try {
        await clickModelAction(page, "Share");
        await expect(dialog.getByRole("alert")).toBeVisible();
        await expect(dialog.getByRole("button", { name: "Retry" })).toBeVisible();
        await expect(dialog.getByText("No share links yet.")).toHaveCount(0);
        await expect(dialog.getByRole("textbox", { name: "New link (copy it now)" })).toHaveCount(
          0,
        );
      } finally {
        await page.context().setOffline(false);
      }

      await dialog.getByRole("button", { name: "Retry" }).click();
      await dialog.getByRole("button", { name: "Revoke" }).click();
      await expect(dialog.getByText("No share links yet.")).toBeVisible();
      await page.goto(url);
      await expect(
        page.getByText("This share link is invalid, expired, or revoked."),
      ).toBeVisible();
    },
  );

  test("revoking a share link breaks the public page", async ({ page }) => {
    const name = `e2e-rvk-${Date.now()}`;
    await uploadGcodeModel(page, name);
    await openShareDialog(page, name);

    const url = await createLinkAndGetUrl(page);
    await page.goto(url);
    await expect(page.getByRole("heading", { name })).toBeVisible();

    // Reopen the dialog and revoke the (only) active link.
    await openShareDialog(page, name);
    await page.getByRole("button", { name: "Revoke" }).click();
    // Revoked links are removed from the list entirely.
    await expect(page.getByText("No share links yet.")).toBeVisible();

    // The token now 404s — the public page shows the error state.
    await page.goto(url);
    await expect(page.getByText("This share link is invalid, expired, or revoked.")).toBeVisible();
  });
});
