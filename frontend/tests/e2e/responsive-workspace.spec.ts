/** The shell keeps search, Home and navigation usable with a narrow work area. */
import { expect, test, type Page } from "@playwright/test";
import { localeDefinitions } from "../../src/locales/catalogs";
import { aSearchResult, searchConfiguration, searchResponse } from "../../src/test-support/search";
import { similarityStatus } from "../../src/test-support/similarity";
import { storageInventoryReport } from "../../src/test-support/storage-inventory";
import { useMockApi } from "./_setup";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";

useMockApi();

test.use({ viewport: { width: 320, height: 568 } });

async function expectSearchHintToFit(page: Page) {
  const field = page.getByRole("searchbox", { name: "Buscar en la biblioteca" });
  await expect(field).toHaveCount(1);
  await expect(field).toBeInViewport();
  await page.evaluate(() => document.fonts.ready);
  const space = await field.evaluate((el: HTMLInputElement) => {
    const css = getComputedStyle(el);
    const canvas = document.createElement("canvas").getContext("2d")!;
    canvas.font = css.font;
    return (
      el.clientWidth -
      parseFloat(css.paddingLeft) -
      parseFloat(css.paddingRight) -
      canvas.measureText(el.placeholder).width
    );
  });
  expect(space).toBeGreaterThanOrEqual(0);
}

test.describe("Pixel 9", () => {
  test.use(PIXEL_9);

  test("fits the Spanish More sheet above the dock with browser controls visible", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 412, height: 804 });
    await page.addInitScript(() => {
      localStorage.setItem("printstash.locale", "es");
      localStorage.setItem("printstash.theme", "dark");
    });
    await page.goto("/materials");
    const more = page.getByRole("button", { name: "Más", exact: true });
    await more.tap();
    const sheet = page.getByRole("menu", { name: "Más", exact: true });
    const logout = sheet.getByRole("menuitem", { name: "Cerrar sesión" });
    await expect(logout).toBeInViewport({ ratio: 1 });
    await logout.tap({ trial: true });
    const bounds = (await sheet.boundingBox())!;
    const dock = page.getByRole("navigation", { name: "Navegación" });
    expect(bounds.height).toBeLessThan(804 * 0.7);
    expect(bounds.y + bounds.height).toBeLessThanOrEqual((await dock.boundingBox())!.y + 1);
    const targets = await sheet.locator('[role^="menuitem"]').evaluateAll((items) =>
      items.every((item) => {
        const rect = item.getBoundingClientRect();
        return (
          rect.height >= 44 &&
          item.scrollWidth <= item.clientWidth + 1 &&
          item.contains(
            document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2),
          )
        );
      }),
    );
    expect(targets).toBe(true);
    await expect(sheet.getByRole("menuitem", { name: "Materiales" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    await expect(sheet.getByRole("menuitem", { name: "Atajos de teclado" })).toHaveCount(0);
    const mcp = (await sheet.getByRole("menuitem", { name: "Conectar MCP" }).boundingBox())!;
    const trash = (await sheet.getByRole("menuitem", { name: "Papelera" }).boundingBox())!;
    const docs = (await sheet.getByRole("menuitem", { name: "Documentación" }).boundingBox())!;
    expect(mcp.width).toBeCloseTo(trash.width + docs.width, 0);
    expect(trash.y).toBe(docs.y);
    await sheet.getByRole("menuitemradio", { name: "Claro" }).tap();
    await expect(sheet.getByRole("menuitemradio", { name: "Claro" })).toBeChecked();
    await sheet.getByRole("menuitem", { name: /Idioma/ }).tap();
    await expect(page.getByRole("menuitemradio", { name: "English" })).toBeInViewport();
    await page.keyboard.press("Escape");
    await expect(sheet.getByRole("menuitem", { name: /Idioma/ })).toBeFocused();
    await sheet.getByRole("menuitem", { name: "Cerrar", exact: true }).tap();
    await expect(more).toBeFocused();
    await expect(sheet).toHaveCount(0);
  });

  test("leaves keyboard help out of touch navigation after rotating", async ({ page }) => {
    await page.goto("/materials");
    const shortcuts = page.getByRole("button", { name: "Keyboard shortcuts" });
    const workspace = page.getByRole("button", { name: "My workspace" });
    for (const viewport of [
      PIXEL_9_LANDSCAPE,
      { width: 768, height: 1024 },
      { width: 1024, height: 768 },
      { width: 1366, height: 1024 },
    ]) {
      await page.setViewportSize(viewport);
      await expect(workspace).toBeVisible();
      await expect(shortcuts).toBeHidden();
    }
    await page.keyboard.press("Shift+?");
    await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  });

  test("dismisses More over the header without activating the page underneath", async ({
    page,
  }) => {
    await page.goto("/inbox");
    const more = page.getByRole("button", { name: "More", exact: true });
    const sheet = page.getByRole("menu", { name: "More", exact: true });
    const home = page.getByRole("link", { name: "PrintStash", exact: true });
    const { x, y, width, height } = (await home.boundingBox())!;
    await more.tap();
    await expect(sheet).toBeInViewport({ ratio: 1 });
    await page.touchscreen.tap(x + width / 2, y + height / 2);
    await expect(more).toHaveAttribute("aria-expanded", "false");
    await expect(page).toHaveURL(/\/inbox$/);
    await more.tap();
    await sheet.getByRole("menuitem", { name: "Statistics" }).tap();
    await expect(page).toHaveURL(/\/statistics/);
    await expect(sheet).toHaveCount(0);
  });

  test("keeps keyboard focus on the workspace control across rotation", async ({ page }) => {
    await page.goto("/materials");
    const more = page.getByRole("button", { name: "More", exact: true });
    const account = page.getByRole("button", { name: "My workspace", exact: true });
    const logout = page.getByRole("menuitem", { name: "Log out" });
    await more.tap();
    await expect(page.getByRole("menuitem", { name: "Close", exact: true })).toBeFocused();
    await page.keyboard.press("End");
    await expect(logout).toBeFocused();
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await expect(account).toBeFocused();
    await expect(account).toBeInViewport({ ratio: 1 });
    await expect(logout).toBeHidden();
    await account.press("Enter");
    await expect(page.getByRole("menuitem", { name: "Settings", exact: true })).toBeFocused();
    await page.setViewportSize(PIXEL_9.viewport);
    await expect(more).toBeFocused();
    await expect(logout).toBeHidden();
  });

  test("keeps More aligned when the bottom safe area changes", async ({ page, context }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/materials");
    const dock = page.getByRole("navigation", { name: "Navigation" });
    const sheet = page.getByRole("menu", { name: "More", exact: true });
    const gap = async () => {
      const bar = await dock.boundingBox();
      const panel = await sheet.boundingBox();
      return bar!.y - (panel!.y + panel!.height);
    };
    await dock.getByRole("button", { name: "More" }).tap();
    await expect(sheet).toBeInViewport({ ratio: 1 });
    await expect.poll(gap).toBe(0);
    // System bars can change padding without resizing the viewport or the trigger.
    const device = await context.newCDPSession(page);
    try {
      await device.send("Emulation.setSafeAreaInsetsOverride", { insets: { bottom: 26 } });
      await expect(dock).toHaveCSS("padding-bottom", "26px");
      await expect.poll(gap).toBe(0);
      await page.keyboard.press("End");
      await page.setViewportSize({ width: 568, height: 320 });
      const last = sheet.getByRole("menuitem", { name: "Log out" });
      await expect(last).toBeFocused();
      await expect(last).toBeInViewport({ ratio: 1 });
    } finally {
      await device.detach();
    }
  });

  test("slides More above a stationary dock in both directions", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto("/inbox");
    const more = page.getByRole("button", { name: "More", exact: true });
    const dock = page.getByRole("navigation", { name: "Navigation" });
    const sheet = page.getByRole("menu", { name: "More", exact: true });
    const position = await dock.boundingBox();
    const slides = await page.evaluateHandle(() => {
      const positions: number[] = [];
      document.addEventListener("transitionrun", (event) => {
        const panel = event.target;
        if (
          panel instanceof HTMLElement &&
          panel.getAttribute("role") === "menu" &&
          (event.propertyName === "transform" || event.propertyName === "translate")
        )
          positions.push(panel.getBoundingClientRect().top);
      });
      return positions;
    });
    await more.tap();
    await expect(sheet).toBeInViewport({ ratio: 1 });
    await more.tap();
    await expect(page.locator('[role="menu"][aria-label="More"]')).toHaveCount(0);
    const [opening, closing] = await slides.jsonValue();
    expect(opening).toBeGreaterThan(closing);
    expect(await dock.boundingBox()).toEqual(position);
  });

  test("settles More immediately with reduced motion", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/inbox");
    const more = page.getByRole("button", { name: "More", exact: true });
    await more.tap();
    const sheet = page.getByRole("menu", { name: "More", exact: true });
    await expect(sheet).toBeInViewport({ ratio: 1 });
    expect(await sheet.evaluate((el) => el.getAnimations().length)).toBe(0);
    await page.keyboard.press("End");
    await expect(sheet.getByRole("menuitem", { name: "Log out" })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(more).toBeFocused();
    await expect(page.locator('[role="menu"][aria-label="More"]')).toHaveCount(0);
  });

  test("opens filter categories by touch without requesting text entry", async ({ page }) => {
    await page.goto("/");
    const trigger = page.getByRole("button", { name: "Filters", exact: true });
    await trigger.tap();
    const picker = page.getByRole("dialog", { name: "Filter Models" });
    await expect(picker).toBeFocused();
    await picker.getByRole("button", { name: "Uploaded", exact: true }).tap();
    await expect(picker.getByLabel("After", { exact: true })).toBeInViewport();
    const search = picker.getByRole("searchbox");
    await expect(search).not.toBeFocused();
    await picker.getByRole("button", { name: "Back", exact: true }).tap();
    await expect(search).not.toBeFocused();
    await search.tap();
    await expect(search).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
  });

  test("keeps Spanish search usable across rotation", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/search");
    await expectSearchHintToFit(page);
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await expectSearchHintToFit(page);
    const field = page.getByRole("searchbox", { name: "Buscar en la biblioteca" });
    await field.tap();
    await field.fill("test");
    await expect(page).toHaveURL(/[?&]q=test/);
    await page.setViewportSize(PIXEL_9.viewport);
    await expect(field).toHaveCount(1);
    await expect(field).toBeInViewport();
    await expect(field).toHaveValue("test");
    await page.getByRole("link", { name: "Inicio", exact: true }).tap();
    await expect(page).toHaveURL(/\/home$/);
  });
});

test.describe("Workspace navigation", () => {
  test("opens Home in one tap from the end of a phone page", async ({ page }) => {
    await page.goto("/settings?section=design");
    const nav = page.getByRole("navigation", { name: "Navigation" });
    const home = nav.getByRole("link", { name: "Home", exact: true });
    await page.getByRole("combobox", { name: "Display currency" }).scrollIntoViewIfNeeded();
    await expect(home).toBeInViewport({ ratio: 1 });
    await expect(nav.getByRole("link").first()).toHaveAttribute("href", "/home");
    await home.click();
    await expect(page).toHaveURL(/\/home$/);
    await expect(home).toHaveAttribute("aria-current", "page");
    const more = nav.getByRole("button", { name: "More" });
    await expect(more).not.toHaveAttribute("aria-current");
    await more.click();
    await expect(page.getByRole("menuitem", { name: "Settings", exact: true })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "Home", exact: true })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.goto("/search");
    await expect(page.getByRole("searchbox", { name: "Search library" })).toBeInViewport();
    const library = nav.getByRole("link", { name: "Library", exact: true });
    await expect(library).toHaveAttribute("aria-current", "page");
    await library.click();
    await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    await expect(home).not.toHaveAttribute("aria-current");
  });

  for (const [locale, definition] of Object.entries(localeDefinitions)) {
    test(`keeps phone navigation labels legible in ${locale}`, async ({ page }) => {
      await page.addInitScript(
        (language) => localStorage.setItem("printstash.locale", language),
        locale,
      );
      await page.goto("/inbox");
      const nav = page.getByRole("navigation", { name: definition.messages.Navigation });
      await expect(nav.getByRole("link")).toHaveCount(4);
      await page.evaluate(() => document.fonts.ready);
      await expect(nav.getByRole("button")).toBeInViewport({ ratio: 1 });
      for (const [width, height] of [
        [412, 923],
        [390, 844],
        [320, 568],
      ] as const) {
        await page.setViewportSize({ width, height });
        const measurements = await nav.evaluate((el) => {
          const bar = el.getBoundingClientRect();
          let previous = bar.left;
          return [...el.querySelectorAll("a, button")].map((control, index) => {
            const label = control.querySelector(":scope > span:last-child")!;
            const icon = control.querySelector("svg")!.getBoundingClientRect();
            const words = document.createRange();
            words.selectNodeContents(label);
            const { left, right } = words.getBoundingClientRect();
            const readable = left - previous >= (index === 0 ? 0 : 2) && right <= bar.right;
            previous = right;
            return {
              centered:
                Math.abs(icon.x + icon.width / 2 - bar.x - (bar.width * (index + 0.5)) / 5) < 1,
              singleLine: label.scrollHeight <= parseFloat(getComputedStyle(label).lineHeight) + 1,
              readable,
              touch: control.clientWidth >= 44 && control.clientHeight >= 44,
            };
          });
        });
        expect(measurements).toEqual(
          Array(5).fill({ centered: true, singleLine: true, readable: true, touch: true }),
        );
      }
    });
  }

  test("keeps the result count beside the view switch on phones", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/search?*", (route) =>
      route.fulfill({ json: searchResponse({ items: [aSearchResult()] }) }),
    );
    await page.goto("/search?q=bracket");
    const options = page.getByRole("region", { name: "Search options" });
    const count = options.getByRole("status");
    const view = options.getByRole("group", { name: "Result view" });
    await expect(count).toBeVisible();
    const [a, b] = await Promise.all([count.boundingBox(), view.boundingBox()]);
    expect(Math.abs(a!.y + a!.height / 2 - b!.y - b!.height / 2)).toBeLessThan(2);
    await view.getByRole("button", { name: "List view" }).click();
    await expect(view.getByRole("button", { name: "List view" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  test("opens the Spanish upload from Home on a small phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/home");
    const upload = page.getByRole("main").locator("header").first().getByRole("link");
    await expect(upload).toHaveText("Subir");
    await expect(upload).toBeInViewport({ ratio: 1 });
    await upload.click();
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("keeps the phone toolbar separate from the Spanish Pending heading", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/inbox");
    const toolbar = page.getByRole("banner");
    const title = toolbar.getByText("PrintStash", { exact: true });
    await expect(title).toBeVisible();
    await expect(page.getByRole("heading", { name: "Importaciones pendientes" })).toBeVisible();
    const bounds = (await title.boundingBox())!;
    let end = bounds.x + bounds.width;
    for (const name of ["Buscar", "Subir", "Notificaciones"]) {
      const action = toolbar.getByRole("button", { name, exact: true });
      await expect(action).toBeInViewport({ ratio: 1 });
      const box = (await action.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(end);
      expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
      end = box.x + box.width;
    }
  });

  test("fits the Spanish search prompt on a small phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/search");
    await expectSearchHintToFit(page);
  });

  test("returns to the library from Spanish phone search", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/search");
    const back = page.getByRole("button", { name: "Volver a la biblioteca" });
    await expect(back).toBeInViewport({ ratio: 1 });
    await back.click();
    await expect(page.getByRole("heading", { name: "Biblioteca", level: 1 })).toBeVisible();
  });

  test("fits the Spanish library heading beside phone actions", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/?type=all&favorites=true");
    const title = page.getByRole("heading", { level: 1, name: "Biblioteca" });
    await expect(title).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    expect(
      await title.evaluate((el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
    ).toBeLessThan(1.1);
  });

  test("opens Materials from the phone workspace menu", async ({ page }) => {
    await page.goto("/inbox");
    const more = page.getByRole("button", { name: "More", exact: true });
    await more.click();
    await page.getByRole("menuitem", { name: "Materials" }).click();
    await expect(page.getByRole("heading", { name: "Materials", exact: true })).toBeVisible();
    await expect(more).toHaveAttribute("aria-current", "page");
  });

  test("offers the keyboard help button on the desktop rail only", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto("/materials");
    await expect(page.getByRole("button", { name: "My workspace" })).toBeVisible();
    const shortcuts = page.getByRole("button", { name: "Keyboard shortcuts" });
    await expect(shortcuts).toBeHidden();
    await page.setViewportSize({ width: 1920, height: 1080 });
    await shortcuts.click();
    await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  });

  test("keeps a search field when the tablet sidebar closes", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/search?q=bracket");
    const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(toggle).toBeVisible();
    if ((await toggle.getAttribute("aria-expanded")) === "false") await toggle.click();
    const search = page.getByRole("searchbox", { name: "Search library" });
    await expect(search).toHaveValue("bracket");
    await toggle.click();
    await expect(search).toBeInViewport();
    await expect(search).toHaveValue("bracket");
  });

  test("keeps landscape navigation targets separate", async ({ page }) => {
    await page.setViewportSize({ width: 844, height: 390 });
    await page.goto("/profiles");
    const nav = page.getByRole("navigation", { name: "Navigation" });
    const workspace = nav.getByRole("button", { name: "My workspace" });
    await workspace.scrollIntoViewIfNeeded();
    await expect(workspace).toBeInViewport({ ratio: 1 });
    const controls = nav.getByRole("link").or(nav.getByRole("button"));
    expect(
      await controls.evaluateAll((items) => {
        const boxes = items.map((el) => el.getBoundingClientRect());
        return boxes.every((box, i) => i === 0 || box.top >= boxes[i - 1].bottom);
      }),
    ).toBe(true);
  });

  test("reserves a usable page beside a wide saved sidebar", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
    await page.goto("/profiles");
    const pane = page.getByRole("complementary", { name: "Library" });
    await expect(pane).toBeInViewport({ ratio: 1 });
    const main = page.getByRole("main");
    expect(await main.evaluate((el) => el.clientWidth)).toBeGreaterThanOrEqual(450);
    const handle = pane.getByRole("separator", { name: "Resize collections sidebar" });
    await expect(handle).toHaveAttribute("aria-valuenow", "256");
    await expect(handle).toHaveAttribute("aria-valuemax", "256");
    await expect(page.getByRole("button", { name: "New filament preset" })).toBeInViewport({
      ratio: 1,
    });
    await page.setViewportSize({ width: 1366, height: 768 });
    await expect.poll(() => pane.evaluate((el) => el.getBoundingClientRect().width)).toBe(520);
  });

  test("keeps short tab groups readable on small phones", async ({ page }) => {
    await page.route("**/api/v1/similarity/status", (route) =>
      route.fulfill({ json: similarityStatus({ enabled: false }) }),
    );
    await page.goto("/library/similar");
    const settings = page.getByRole("tab", { name: "Analysis settings", exact: true });
    const history = page.getByRole("tab", { name: "Analysis history", exact: true });
    await expect(history).toBeInViewport({ ratio: 1 });
    await expect(settings).toBeInViewport({ ratio: 1 });
    const help = page.getByText(/^Analysis is turned off/);
    await expect(help).toBeVisible();
    expect(await help.evaluate((el) => el.clientWidth)).toBeGreaterThan(160);
    await history.click();
    await expect(history).toHaveAttribute("aria-selected", "true");
    const matches = page.getByRole("tab", { name: "Matches", exact: true });
    await expect(matches).toBeInViewport({ ratio: 1 });
    expect(
      await matches.evaluate((el) => {
        const text = document.createRange();
        text.selectNodeContents(el);
        return text.getClientRects().length;
      }),
    ).toBe(1);
  });

  test("keeps the last search result reachable in landscape", async ({ page }) => {
    await page.setViewportSize({ width: 844, height: 390 });
    const items = Array.from({ length: 8 }, (_, i) =>
      aSearchResult({
        subject_id: i + 1,
        name: `Part ${i + 1}`,
        href: `/models/${i + 1}`,
      }),
    );
    await page.route("**/api/v1/search?*", (route) =>
      route.fulfill({ json: searchResponse({ items, outcome: "results" }) }),
    );
    await page.goto("/search?q=part");
    const last = page.getByRole("list", { name: "Search results" }).getByRole("listitem").last();
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
    await expect(last).toContainText("Part 8");
  });

  test("keeps the end of the phone menu reachable", async ({ page }) => {
    await page.goto("/inbox");
    await page.getByRole("button", { name: "More", exact: true }).click();
    const logout = page.getByRole("menuitem", { name: "Log out" });
    await expect(logout).toBeVisible();
    const targets = await page
      .getByRole("menuitem")
      .evaluateAll((items) => items.map((item) => item.getBoundingClientRect().height));
    expect(Math.min(...targets)).toBeGreaterThanOrEqual(44);
    await page.setViewportSize({ width: 667, height: 320 });
    await logout.scrollIntoViewIfNeeded();
    await expect(logout).toBeInViewport({ ratio: 1 });
    await logout.click({ trial: true });
    const nav = page.getByRole("navigation", { name: "Navigation" });
    const bounds = (await logout.boundingBox())!;
    expect(bounds.y + bounds.height).toBeLessThan((await nav.boundingBox())!.y);
  });

  test("keeps Getting started readable beside the tablet tree", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
    await page.route("**/api/v1/setup/prepare-storage", (route) =>
      route.fulfill({ json: { ready: true, storage_provider: "local", checks: [] } }),
    );
    await page.goto("/getting-started");
    const primary = page.getByText("Account and storage ready");
    const optional = page.getByRole("heading", { name: "What else can I set up?" });
    await expect(primary).toBeVisible();
    await expect(optional).toBeVisible();
    expect(await optional.evaluate((el) => el.getBoundingClientRect().top)).toBeGreaterThan(
      await primary.evaluate((el) => el.getBoundingClientRect().bottom),
    );
  });
});

test.describe("Workshop summaries", () => {
  test("switches between both recent model views on a Spanish phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "recent_models", x: 0, y: 0, w: 12, h: 5 }] },
      }),
    );
    await page.goto("/home");
    const strip = page.getByRole("tablist", { name: "Modelos", exact: true });
    await strip.scrollIntoViewIfNeeded();
    await expect(strip.getByRole("tab")).toHaveCount(2);
    expect(await strip.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const printed = strip.getByRole("tab", { name: "Impresos recientemente" });
    await printed.click();
    await expect(printed).toHaveAttribute("aria-selected", "true");
  });

  test("shows every storage use below the phone disk meter", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "storage", x: 0, y: 0, w: 4, h: 3 }] },
      }),
    );
    await page.route("**/api/v1/storage/inventory", (route) =>
      route.fulfill({
        json: {
          ...storageInventoryReport,
          inventory: {
            ...storageInventoryReport.inventory,
            logical_bytes: 500000000,
            unique_owned_bytes: 500000000,
            backup_bytes: 100000000,
            provider_capacity: {
              ...storageInventoryReport.inventory.provider_capacity,
              status: "measured",
              total_bytes: 480000000000,
              available_bytes: 81000000000,
              used_bytes: 399000000000,
              method: "statvfs",
              reliability: "measured",
            },
            buckets: ["live", "owned", "trash"].map((lifecycle) => ({
              lifecycle,
              category: "file",
              count: 1,
              logical_bytes: 100000000,
              external_bytes: 0,
            })),
          },
        },
      }),
    );
    await page.goto("/home");
    const rows = page.getByRole("list", { name: "Almacenamiento por uso" }).getByRole("listitem");
    await expect(rows).toHaveCount(5);
    await rows.last().scrollIntoViewIfNeeded();
    await expect(rows.last()).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("heading", { name: "Almacenamiento", exact: true })).toBeVisible();
  });

  test("fits the Spanish system load chart beneath the phone gauges", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "system_load", x: 0, y: 0, w: 4, h: 3 }] },
      }),
    );
    await page.route("**/api/v1/system/load", (route) =>
      route.fulfill({
        json: {
          cpus: 4,
          load: { one: 4, five: 1.5, fifteen: 1 },
          memory: { used_bytes: 4294967296, total_bytes: 17179869184 },
          uptime_seconds: 7200,
        },
      }),
    );
    await page.goto("/home");
    const widget = page.getByRole("region", { name: "Carga del sistema" });
    await expect(widget.getByText("Carga del procesador", { exact: true })).toBeVisible();
    const reading = widget
      .getByText(/^100\s*%$/)
      .filter({ visible: true })
      .first();
    await expect(reading).toBeVisible();
    const space = await reading.evaluate((el) => {
      const ring = el.parentElement!.querySelector("circle")!;
      const width = ring.getBoundingClientRect().width;
      const inner =
        width * (1 - Number(ring.getAttribute("stroke-width")) / (ring.r.baseVal.value * 2));
      return inner - el.getBoundingClientRect().width;
    });
    expect(space).toBeGreaterThan(2);
    const trend = widget.getByRole("figure");
    await trend.scrollIntoViewIfNeeded();
    await expect(trend).toBeInViewport({ ratio: 1 });
    expect(
      await trend.evaluate((el) => el.parentElement!.scrollHeight - el.parentElement!.clientHeight),
    ).toBeLessThanOrEqual(1);
  });

  test("shows the full monthly summary in a stacked Home widget", async ({ page }) => {
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "print_month", x: 0, y: 0, w: 12, h: 2 }] },
      }),
    );
    await page.route("**/api/v1/models/stats/prints?*", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        json: {
          ...(await response.json()),
          total_prints: 17,
          total_print_time_s: 4800,
          total_filament_g: 524,
        },
      });
    });
    await page.goto("/home");
    const cost = page
      .getByRole("region", { name: "Last 30 days" })
      .getByText("Filament cost", { exact: true });
    await expect(cost).toBeVisible();
    const summary = page.getByRole("region", { name: "Period summary" });
    expect(await summary.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(
      1,
    );
  });

  test("fits active print progress in the Home card", async ({ page }) => {
    await page.route("**/api/v1/home/layout", (route) =>
      route.fulfill({
        json: { customized: true, widgets: [{ widget: "printers", x: 0, y: 0, w: 12, h: 4 }] },
      }),
    );
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        json: {
          ...(await response.json()),
          active_jobs: 1,
          printers: [
            {
              printer_id: 3,
              name: "Workshop printer",
              status: "printing",
              progress: 0.62,
              current_job_name: "Gear",
              remaining_minutes: 95,
            },
          ],
        },
      });
    });
    await page.goto("/home");
    const progress = page.getByRole("progressbar", { name: "Workshop printer" });
    await expect(progress).toHaveAttribute("aria-valuenow", "62");
    await progress.scrollIntoViewIfNeeded();
    await expect(progress).toBeInViewport({ ratio: 1 });
    const table = page.getByRole("region", { name: "Printers", exact: true }).getByRole("table");
    expect(await table.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(320);
  });
});

async function openWithTabletTree(page: Page, path: string) {
  await page.goto(path);
  const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute("aria-expanded")) === "false") await toggle.click();
  await expect
    .poll(() =>
      page
        .getByRole("main")
        .first()
        .evaluate((el) => el.clientWidth),
    )
    .toBeLessThan(520);
}

test.describe("with the tablet tree open", () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
  });

  test("fits the printer routing controls within the maintenance panel", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto("/printers/3?tab=materials");
    const tree = page.getByRole("button", { name: "Alternar barra lateral" });
    await expect(tree).toBeVisible();
    if ((await tree.getAttribute("aria-expanded")) === "false") await tree.click();
    const panel = page.getByRole("region", { name: "Mantenimiento", exact: true });
    const routing = panel.getByRole("heading", { name: "Enrutamiento" });
    const status = panel.getByText("Acepta impresiones de la cola");
    await expect(status).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    for (const width of [1024, 1180, 768, 320]) {
      await page.setViewportSize({ width, height: width === 768 ? 1024 : 768 });
      await routing.scrollIntoViewIfNeeded();
      expect(await panel.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      expect(
        await status.evaluate(
          (el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight),
        ),
      ).toBeLessThan(3.1);
      for (const name of ["Establecer como predeterminada", "Detener trabajos nuevos"]) {
        const action = panel.getByRole("button", { name });
        await action.scrollIntoViewIfNeeded();
        await expect(action).toBeInViewport({ ratio: 1 });
        await action.click({ trial: true });
      }
    }
  });

  test("keeps all similarity controls inside the tablet form", async ({ page }) => {
    await page.route("**/api/v1/similarity/status", (route) =>
      route.fulfill({ json: similarityStatus() }),
    );
    await openWithTabletTree(page, "/library/similar");
    await page.getByRole("tab", { name: "Analysis settings" }).click();
    const form = page.getByRole("form", { name: "Similar models" });
    const fields = form.getByRole("spinbutton");
    await expect(fields).toHaveCount(4);
    await fields.last().scrollIntoViewIfNeeded();
    await expect(fields.last()).toBeInViewport({ ratio: 1 });
    expect(await form.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });

  test("shows storage names beside sizes on a tablet", async ({ page }) => {
    await page.route("**/api/v1/storage/inventory", (route) =>
      route.fulfill({ json: storageInventoryReport }),
    );
    await page.route("**/api/v1/storage/inventory/collections*", (route) =>
      route.fulfill({
        json: [
          {
            collection_id: 1,
            name: "Tools",
            logical_bytes: 250 * 1024 ** 2,
            external_bytes: 0,
            model_count: 1,
          },
        ],
      }),
    );
    await page.route("**/api/v1/storage/inventory/models*", (route) =>
      route.fulfill({ json: [{ model_id: 1, name: "Bracket", logical_bytes: 250 * 1024 ** 2 }] }),
    );
    await openWithTabletTree(page, "/settings?section=storage");
    await page.getByRole("tab", { name: "Usage", exact: true }).click();
    const collection = page.getByRole("button", { name: /Tools.*250 MB/ });
    await collection.scrollIntoViewIfNeeded();
    const name = collection.getByText("Tools", { exact: true });
    await expect(name).toBeInViewport({ ratio: 1 });
    expect(await name.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await collection.click();
    const model = page.getByRole("link", { name: /Bracket.*250 MB/ }).getByText("Bracket");
    await expect(model).toBeVisible();
    expect(await model.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  });

  test("fits settings fields beside the tablet tree", async ({ page }) => {
    await openWithTabletTree(page, "/settings?section=sso");
    const issuer = page.getByLabel("Issuer URL", { exact: true });
    await issuer.scrollIntoViewIfNeeded();
    await expect(issuer).toBeInViewport({ ratio: 1 });
    expect(await issuer.evaluate((el) => el.clientWidth)).toBeGreaterThan(160);
  });

  test("stacks the image prompt beside an expanded tablet tree", async ({ page }) => {
    await openWithTabletTree(page, "/search?image=1");
    const help = page.getByText(/^Your image is processed locally/);
    await expect(help).toBeVisible();
    expect(await help.evaluate((el) => el.clientWidth)).toBeGreaterThan(180);
  });

  test("keeps the AI setup choices readable beside the tablet tree", async ({ page }) => {
    await page.route("**/api/v1/config/ai-search", (route) =>
      route.fulfill({ json: searchConfiguration() }),
    );
    await page.route("**/api/v1/config/ai-search/generations", (route) =>
      route.fulfill({ json: [] }),
    );
    await page.route("**/api/v1/inference/models", (route) => route.fulfill({ json: [] }));
    await openWithTabletTree(page, "/settings?section=ai-search");
    const local = page.getByText(/^Your library text stays here/);
    await expect(local).toBeVisible();
    expect(await local.evaluate((el) => el.clientWidth)).toBeGreaterThan(160);
  });

  test("keeps rebuild actions with their labels on tablets", async ({ page }) => {
    await openWithTabletTree(page, "/settings?section=work");
    await page.getByRole("tab", { name: "All work types" }).click();
    const rebuild = page.getByRole("listitem").filter({ hasText: "Create all again" }).first();
    await expect(rebuild).toBeVisible();
    const label = rebuild.locator("span").first();
    expect(await label.evaluate((el) => el.clientWidth)).toBeGreaterThan(120);
    const action = rebuild.getByRole("button", { name: "Create all again" });
    await action.scrollIntoViewIfNeeded();
    await expect(action).toBeInViewport({ ratio: 1 });
  });
});
