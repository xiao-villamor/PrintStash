/** Personal report preferences survive reload while access follows the active session. */
import { authedContext, authBundleFor, expect, test } from "./helpers";
import { collapseNavigationSidebar } from "./util";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";

const dashboards = "/api/v1/analytics/dashboards";
const reports = "/api/v1/cost-reports";

test.describe("Personal cost dashboards", () => {
  test("restores a personal cost panel with its saved report filters after a reload", async ({
    page,
  }) => {
    const name = `Costs dashboard ${Date.now()}`;
    let id: number | undefined;
    try {
      await page.goto("/statistics?tab=dashboards");
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: /^(Create|New) dashboard$/ }).click();
      const naming = page.getByRole("dialog", { name: "New dashboard" });
      await naming.getByRole("textbox", { name: "Name" }).fill(name);
      const created = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === dashboards && response.request().method() === "POST",
      );
      await naming.getByRole("button", { name: "Create dashboard" }).click();
      const result = await created;
      expect(result.status()).toBe(201);
      id = (await result.json()).id;

      const adding = page.getByRole("dialog", { name: "Add panels" });
      await adding.getByRole("button", { name: /^Cost/ }).click();
      await adding.getByRole("checkbox", { name: "Manufacturing cost" }).click();
      const added = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${dashboards}/${id}` &&
          response.request().method() === "PATCH",
      );
      await adding.getByRole("button", { name: "Add 1 panel" }).click();
      expect((await added).ok()).toBe(true);
      await page.getByRole("button", { name: "Edit Manufacturing cost" }).click();
      const panel = page.getByRole("region", { name: "Manufacturing cost" });
      await panel.getByRole("spinbutton", { name: "Rolling range in days" }).fill("12");
      await panel.getByRole("textbox", { name: "Report currency" }).fill("JPY");
      await panel.getByRole("textbox", { name: "Report time zone" }).fill("Asia/Tokyo");
      const saved = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === `${dashboards}/${id}` &&
          response.request().method() === "PATCH",
      );
      await panel.getByRole("button", { name: "Save" }).click();
      const stored = await saved;
      expect(stored.ok()).toBe(true);
      expect((await stored.json()).panels).toMatchObject([
        { days: 12, currency: "JPY", timezone: "Asia/Tokyo", scope: "global" },
      ]);

      const read = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return url.pathname === reports && url.searchParams.get("currency") === "JPY";
      });
      await page.reload();
      const report = await read;
      expect(report.ok()).toBe(true);
      const params = new URL(report.url()).searchParams;
      expect(params.get("timezone")).toBe("Asia/Tokyo");
      expect(Date.parse(params.get("end")!) - Date.parse(params.get("start")!)).toBe(
        12 * 86_400_000,
      );
      await expect(panel.getByRole("link", { name: "Open cost reports" })).toHaveAttribute(
        "href",
        "/statistics?tab=costs&view=reports",
      );
    } finally {
      if (id !== undefined)
        expect((await page.request.delete(`${dashboards}/${id}`)).status()).toBe(204);
    }
  });

  test("retires an open cost panel on the next read after admin revocation", async ({
    page,
    browser,
    baseURL,
  }) => {
    const username = `cost-panel-admin-${Date.now()}`;
    const password = "test-dashboards-admin";
    const created = await page.request.post("/api/v1/admin/users", {
      data: { username, password },
    });
    expect(created.status()).toBe(201);
    const { id } = await created.json();
    const account = `/api/v1/admin/users/${id}`;
    let secondary: Awaited<ReturnType<typeof authedContext>> | undefined;
    let dashboard: number | undefined;
    try {
      expect((await page.request.patch(account, { data: { is_superuser: true } })).ok()).toBe(true);
      secondary = await authedContext(browser, await authBundleFor(username, password));
      const viewer = secondary.page;
      await viewer.setViewportSize(DESKTOP_CHROMIUM.viewport);
      const configured = await viewer.request.post(new URL(dashboards, baseURL).toString(), {
        data: {
          name: "Cost access",
          panels: [
            {
              id: "delivery",
              kind: "cost_report",
              metric: "delivery",
              scope: "global",
              days: 7,
              currency: "EUR",
              timezone: "UTC",
            },
          ],
        },
      });
      expect(configured.status()).toBe(201);
      dashboard = (await configured.json()).id;

      await viewer.goto(
        new URL(`/statistics?tab=dashboards&dashboard=${dashboard}`, baseURL).toString(),
      );
      await collapseNavigationSidebar(viewer);
      const detail = viewer.getByRole("link", { name: "Open cost reports" });
      await expect(detail).toBeVisible();

      expect((await page.request.patch(account, { data: { is_superuser: false } })).ok()).toBe(
        true,
      );
      const denial = viewer.waitForResponse(
        (response) => new URL(response.url()).pathname === reports,
      );
      await viewer.getByRole("button", { name: "Refresh report" }).click();
      expect([401, 403]).toContain((await denial).status());
      await expect(detail).toHaveCount(0);
    } finally {
      await secondary?.context.close();
      if (dashboard !== undefined) {
        const member = await authBundleFor(username, password);
        const deleted = await page.request.delete(`${dashboards}/${dashboard}`, {
          headers: { Authorization: `Bearer ${member.token}` },
        });
        expect(deleted.status()).toBe(204);
      }
      expect((await page.request.delete(account)).status()).toBe(204);
    }
  });
});
