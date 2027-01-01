/** Materials reads the configured Spoolman catalog through the real backend and session gates. */
import type { SpoolmanStatus } from "@/types";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { authBundleFor, authedContext, expect, test } from "./helpers";
import { collapseNavigationSidebar } from "./util";

const spoolman = "/api/v1/spoolman";
const inventory = `${spoolman}/spools`;
const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

test.describe("Materials", () => {
  test("finds a physical spool in Materials through the real Spoolman proxy", async ({ page }) => {
    const before = await page.request.get(spoolman);
    expect(before.ok()).toBe(true);
    const original: SpoolmanStatus = await before.json();
    const configured = await page.request.put(spoolman, {
      headers: { "If-Match": before.headers().etag ?? "" },
      data: { enabled: true, base_url: `${emulator}/spoolman`, write_enabled: false },
    });
    expect(configured.ok(), await configured.text()).toBe(true);

    try {
      await page.goto("/settings?section=spoolman");
      await collapseNavigationSidebar(page);
      const navigation = page.getByRole("navigation", { name: "Navigation", exact: true });
      await expect(navigation.getByRole("link", { name: "Materials" })).toBeVisible();

      const openMaterials = page.getByRole("link", { name: "Open Materials" });
      await expect(openMaterials).toBeVisible();
      const catalogRead = page.waitForRequest(
        (request) => new URL(request.url()).pathname === inventory && request.method() === "GET",
      );
      await openMaterials.click();
      const request = await catalogRead;
      expect(await request.headerValue("if-match")).toBe(configured.headers().etag);

      await expect(page.getByRole("heading", { level: 1, name: "Materials" })).toBeVisible();
      await expect(navigation.getByRole("link", { name: "Materials" })).toHaveAttribute(
        "aria-current",
        "page",
      );
      const breadcrumb = page.getByRole("navigation", { name: "Breadcrumbs" });
      await expect(breadcrumb.locator('[aria-current="page"]')).toHaveText("Materials");
      const table = page.getByRole("table");
      await expect(table.getByRole("row", { name: /Mock PLA Black.*MockVendor/ })).toBeVisible();

      const search = page.getByRole("searchbox", { name: "Search spools" });
      await search.click();
      await search.pressSequentially("#1999");
      await expect(page.getByText("No spools match your search.")).toBeVisible();
      await expect(search).toBeFocused();
      await search.fill("#1 MockVendor");
      await expect(table.getByRole("row", { name: /Mock PLA Black.*MockVendor/ })).toBeVisible();
    } finally {
      const current = await page.request.get(spoolman);
      const restored = await page.request.put(spoolman, {
        headers: { "If-Match": current.headers().etag ?? "" },
        data: {
          enabled: original.enabled,
          base_url: original.base_url ?? "",
          write_enabled: original.write_enabled,
        },
      });
      expect(restored.ok(), await restored.text()).toBe(true);
    }
  });

  test("keeps Materials outside a member's application routes", async ({
    baseURL,
    browser,
    page,
  }) => {
    if (!baseURL) throw new Error("Expected the local Playwright frontend");
    const username = `materials-member-${Date.now()}`;
    const password = "MaterialsTestMember123";
    const created = await page.request.post("/api/v1/admin/users", {
      data: { username, password },
    });
    expect(created.status()).toBe(201);
    const { id }: { id: number } = await created.json();

    try {
      const viewer = await authedContext(browser, await authBundleFor(username, password));
      try {
        const inventoryRequests: string[] = [];
        viewer.page.on("request", (request) => {
          const path = new URL(request.url()).pathname;
          if (path === spoolman || path === inventory || path === "/api/v1/inventory")
            inventoryRequests.push(path);
        });
        await viewer.page.setViewportSize(DESKTOP_CHROMIUM.viewport);
        await viewer.page.goto(new URL("/materials", baseURL).toString());
        await collapseNavigationSidebar(viewer.page);

        await expect(viewer.page).toHaveURL((url) => url.pathname === "/");
        const navigation = viewer.page.getByRole("navigation", { name: "Navigation", exact: true });
        await expect(
          viewer.page.getByRole("heading", { name: "Library", exact: true }),
        ).toBeVisible();
        await expect(navigation.getByRole("link", { name: "Library" })).toBeVisible();
        await expect(navigation.getByRole("link", { name: "Materials" })).toHaveCount(0);
        await expect(navigation.getByRole("link", { name: "Profiles" })).toBeVisible();
        expect(inventoryRequests).toEqual([]);
      } finally {
        await viewer.context.close();
      }
    } finally {
      const deleted = await page.request.delete(`/api/v1/admin/users/${id}`);
      expect(deleted.status()).toBe(204);
    }
  });
});
