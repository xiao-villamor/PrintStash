/*
 * "Pending Imports" is reachable, in both navigation shells, on nested routes.
 *
 * Desktop puts it in the profile menu and mobile in the bottom bar — two
 * components with two lists, so a route added to one is missing on the platform
 * nobody tested. It is also the screen a user goes to when an import is waiting
 * for them, which means an unreachable entry leaves the import sitting there.
 *
 * The nested-route half is the active-state prefix match: an inbox *detail* page
 * must still mark Pending as current, or the user appears to have navigated out
 * of the section they are looking at.
 */
import { expect, test } from "@playwright/test";

import { useMockApi } from "./_setup";
import { collapseNavigationSidebar } from "../e2e-real/util";

useMockApi();

test.describe("app navigation", () => {
  test("opens Library search from the desktop rail", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    await expect(page.locator("header").getByRole("link", { name: "Similar models" })).toHaveCount(
      0,
    );
    await page.getByRole("link", { name: "Search", exact: true }).click();
    await expect(
      page.getByRole("searchbox", { name: "Search library", exact: true }),
    ).toBeVisible();
  });

  test("desktop toolbar opens Similar models", async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const actions = page.getByRole("main");
    await actions.getByRole("button", { name: "More", exact: true }).click();
    const similar = page.getByRole("menuitem", { name: "Similar models", exact: true });
    await expect(similar).toBeVisible();
    await expect(similar).toHaveAttribute("href", "/library/similar");
    await expect(page.locator('[aria-modal="true"]')).toHaveCount(0);
    await page.screenshot({ path: testInfo.outputPath("similar-entry-desktop.png") });
    await similar.click();
    await expect(page).toHaveURL(/\/library\/similar$/);
    await expect(page.getByRole("heading", { name: "Similar models", exact: true })).toBeVisible();
  });

  test("mobile tab opens Similar models", async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("similar-entry-mobile.png") });

    await page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("button", { name: "More", exact: true })
      .click();
    await page.getByRole("menuitem", { name: "Similar models", exact: true }).click();

    await expect(page).toHaveURL(/\/library\/similar$/);
    await expect(page.getByRole("heading", { name: "Similar models" })).toBeVisible();
  });

  test("desktop Pending panel stays reachable on nested routes", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    for (const route of ["/", "/inbox/41"]) {
      await page.goto(route);
      const pending = page
        .getByRole("navigation", { name: "Navigation" })
        .getByRole("link", { name: "Pending", exact: true });
      await expect(pending).toHaveAttribute("href", "/inbox");
      await pending.click();
      await expect(pending).toHaveAttribute("aria-expanded", "true");
      await expect(page.getByRole("complementary", { name: "Pending Imports" })).toBeVisible();
    }
  });

  test("mobile navigation reaches Pending Imports and stays active on detail routes", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");

    const pending = page.getByRole("link", { name: "Pending" });
    await expect(pending).toHaveAttribute("href", "/inbox");
    await pending.click();
    await expect(page).toHaveURL(/\/inbox$/);
    await expect(page.getByRole("heading", { name: "Pending Imports" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Pending" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/inbox/41");
    await expect(page.getByRole("link", { name: "Pending" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});

for (const width of [1280, 390]) {
  test(`${width === 1280 ? "desktop" : "mobile"} navigation omits Builds`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    if (width === 1280) {
      await page.getByRole("button", { name: "My workspace" }).click();
      await expect(page.getByRole("menuitem", { name: "Builds", exact: true })).toHaveCount(0);
      await page.keyboard.press("Escape");
      await page
        .getByRole("navigation", { name: "Navigation" })
        .getByRole("link", { name: "Profiles", exact: true })
        .click();
    } else {
      await page.locator("nav").getByRole("button", { name: "More", exact: true }).click();
      const more = page.getByRole("menu");
      await expect(more.getByRole("menuitem", { name: "Builds", exact: true })).toHaveCount(0);
      await more.getByRole("menuitem", { name: "Profiles", exact: true }).click();
      await expect(more).toHaveCount(0);
    }
    await expect(page).toHaveURL(/\/profiles$/);
    await expect(page.getByRole("heading", { name: "Profiles", exact: true })).toBeVisible();
  });
}

test.describe("desktop workspace quick access", () => {
  test("opens Connect MCP beside the workspace menu", async ({ page }, testInfo) => {
    const url = "https://vault.example.com/mcp";
    await page.route("**/api/v1/config/mcp", (route) => route.fulfill({ json: { url } }));
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const account = page.getByRole("button", { name: "My workspace" });
    await account.click();
    const workspace = page.getByRole("menu", { name: "", exact: true });
    const trigger = workspace.getByRole("menuitem", { name: "Connect MCP" });
    // An opening menu focuses its first item on the next frame. Wait for it,
    // or that focus can land between focusing the trigger and the key press.
    await expect(workspace.getByRole("menuitem").first()).toBeFocused();
    await trigger.press("ArrowRight");
    const submenu = page.getByRole("menu", { name: "Connect MCP" });
    const claude = submenu.getByRole("menuitem", { name: "Claude" });
    await expect(claude).toHaveAttribute("href", /\/customize\/connectors\?/);
    await page.keyboard.press("Home");
    await expect(claude).toBeFocused();
    const link = new URL((await claude.getAttribute("href"))!);
    expect(link.searchParams.get("connectorUrl")).toBe(url);
    await expect
      .poll(async () => {
        const parentBox = await workspace.boundingBox();
        const submenuBox = await submenu.boundingBox();
        return parentBox && submenuBox ? submenuBox.x - parentBox.x - parentBox.width : -1;
      })
      .toBeGreaterThanOrEqual(0);
    await page.screenshot({ path: testInfo.outputPath("connect-mcp-workspace.png") });
    await page.keyboard.press("ArrowLeft");
    await expect(submenu).toHaveCount(0);
    await expect(trigger).toBeFocused();
    await trigger.click();
    await expect(submenu).toBeVisible();
    await expect(claude).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(account).toBeFocused();
  });

  test("keeps workspace choices within the viewport beside the rail", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const collections = page.getByRole("complementary", { name: "Library", exact: true });
    await expect(collections.getByRole("treeitem", { name: "maraio", exact: true })).toBeVisible();
    const trigger = page.getByRole("button", { name: "My workspace", exact: true });
    await trigger.click();
    const menu = page.getByRole("menu");
    await expect(menu.getByRole("menuitem", { name: "Statistics", exact: true })).toBeVisible();
    await expect(menu.getByRole("menuitem", { name: "Printers", exact: true })).toHaveCount(0);
    const box = await menu.boundingBox();
    const anchor = await trigger.boundingBox();
    expect(box).not.toBeNull();
    expect(anchor).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(anchor!.x + anchor!.width);
    expect(box!.x + box!.width).toBeLessThanOrEqual(1920);
    expect(box!.y).toBeGreaterThanOrEqual(0);
    expect(box!.y + box!.height).toBeLessThanOrEqual(1080);
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("link", { name: "Printers", exact: true })
      .click();
    await expect(page).toHaveURL(/\/printers$/);
    await expect(
      page
        .getByRole("navigation", { name: "Navigation" })
        .getByRole("link", { name: "Printers", exact: true }),
    ).toHaveAttribute("aria-current", "page");
  });
});

test.describe("desktop Saved views quick access", () => {
  test("returns focus to Manage without collapsing the saved views panel", async ({ page }) => {
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const rail = page.getByRole("navigation", { name: "Navigation" });
    const trigger = rail.getByRole("button", { name: "Saved views", exact: true });
    await trigger.click();
    const manage = page.getByRole("button", { name: "Manage saved views" });
    await manage.click();
    const dialog = page.getByRole("dialog", { name: "Saved views" });
    await expect(dialog).toBeVisible();
    await expect(trigger).toHaveAttribute("aria-pressed", "true");
    await expect(manage).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(manage).toBeFocused();
    await expect(manage).toHaveAttribute("aria-expanded", "false");
    await expect(trigger).toHaveAttribute("aria-pressed", "false");
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await manage.click();
    await expect(dialog).toBeVisible();
    await trigger.click();
    await expect(dialog).toHaveCount(0);
    await expect(trigger).toBeFocused();
    await expect(trigger).toHaveAttribute("aria-expanded", "false");
    await trigger.click();
    await expect(manage).toHaveAttribute("aria-expanded", "false");
  });

  test("opens the manager once when arriving from another route", async ({ page }) => {
    await page.goto("/search");
    await collapseNavigationSidebar(page);
    const rail = page.getByRole("navigation", { name: "Navigation" });
    const trigger = rail.getByRole("button", { name: "Saved views", exact: true });
    await trigger.click();
    await page.getByRole("button", { name: "Manage saved views" }).click();
    await expect(page).toHaveURL((url) => url.pathname === "/");
    const dialog = page.getByRole("dialog", { name: "Saved views" });
    await expect(dialog).toBeVisible();
    await expect(trigger).toHaveAttribute("aria-pressed", "true");
    await page.goBack();
    await expect(page).toHaveURL((url) => url.pathname === "/search");
    await expect(dialog).toHaveCount(0);
    await page.goForward();
    await expect(page).toHaveURL((url) => url.pathname === "/");
    await expect(trigger).toHaveAttribute("aria-controls", "collections-pane");
    await expect(trigger).toHaveAttribute("aria-pressed", "false");
    await expect(dialog).toHaveCount(0);
  });

  test("opens saved views in the sidebar without covering the Library", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const trigger = page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("button", { name: "Saved views", exact: true });
    await trigger.click();
    const panel = page.getByRole("complementary", { name: "Saved views", exact: true });
    await expect(panel).toBeVisible();
    await expect(panel.getByRole("button", { name: "Manage saved views" })).toBeVisible();
    const box = await panel.boundingBox();
    const content = await page.getByRole("main").boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.y).toBeGreaterThanOrEqual(0);
    expect(box!.y + box!.height).toBeLessThanOrEqual(1080);
    expect(box!.x + box!.width).toBeLessThanOrEqual(content!.x);
    await page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("link", { name: "Library", exact: true })
      .click();
    await expect(page.getByRole("complementary", { name: "Library", exact: true })).toBeVisible();
  });
});

test.describe("language choices", () => {
  for (const { locale, name, workspace, library } of [
    { locale: "de", name: "Deutsch", workspace: "Mein Arbeitsbereich", library: "Bibliothek" },
    { locale: "zh-CN", name: "简体中文", workspace: "我的工作区", library: "模型库" },
  ]) {
    test(`keeps the app in ${locale} after a reload`, async ({ page }) => {
      await page.goto("/");
      await page.getByRole("button", { name: "My workspace", exact: true }).click();
      await page.getByRole("menuitem", { name: "Language: English", exact: true }).click();
      await page
        .getByRole("menu", { name: "Language", exact: true })
        .getByRole("menuitemradio", { name, exact: true })
        .click();
      await expect(page.getByRole("button", { name: workspace, exact: true })).toBeVisible();

      await page.reload();

      await expect(
        page.getByRole("heading", { name: library, level: 1, exact: true }),
      ).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
    });
  }

  test("changes language from the workspace menu using the keyboard", async ({ page }) => {
    await page.goto("/");
    const trigger = page.getByRole("button", { name: "My workspace", exact: true });
    await trigger.click();
    const language = page.getByRole("menuitem", { name: "Language: English", exact: true });
    await language.focus();
    await page.keyboard.press("ArrowRight");
    const picker = page.getByRole("menu", { name: "Language", exact: true });
    const english = picker.getByRole("menuitemradio", { name: "English", exact: true });
    await expect(english).toHaveAttribute("aria-checked", "true");
    await english.focus();
    await page.keyboard.press("ArrowDown");
    const spanish = picker.getByRole("menuitemradio", { name: "Español", exact: true });
    await expect(spanish).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("menuitem", { name: "Idioma: Español", exact: true }),
    ).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Mi espacio de trabajo", exact: true }),
    ).toBeFocused();
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Biblioteca", level: 1, exact: true }),
    ).toBeVisible();
  });
});
