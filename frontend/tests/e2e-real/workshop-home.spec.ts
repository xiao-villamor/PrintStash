/** Home opens by default while preserving explicit routes and account boundaries. */
import type { APIRequestContext } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { PIXEL_9 } from "../playwright-mobile";
import { ADMIN, expect, test as realTest, type Page } from "./helpers";
import { collapseNavigationSidebar, completedJob, modelCard, openModelPage, stlFor } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;
const designSettings = "/settings?section=design";
const memberPassword = "HomeBrowserPass123";

type NamedRow = { id: number; name: string };
type LibraryFixture = {
  collection: NamedRow & { path: string };
  model: NamedRow;
};

const test = realTest.extend<{
  adminApi: APIRequestContext;
  interactivePage: Page;
  pausedPrinter: NamedRow;
}>({
  adminApi: async ({ page }, use) => {
    await use(page.request);
  },
  interactivePage: async ({ page: _seededPage, browser, baseURL }, use) => {
    // The seeded page finishes the real backend's setup before opening a fresh context.
    const context = await browser.newContext({ ...DESKTOP_CHROMIUM, baseURL });
    try {
      await use(await context.newPage());
    } finally {
      await context.close();
    }
  },
  pausedPrinter: async ({ adminApi }, use) => {
    const created = await adminApi.post("/api/v1/printers", {
      data: {
        name: `Home printer ${Date.now()}`,
        provider: "moonraker",
        moonraker_url: emulator,
      },
    });
    expect(created.status()).toBe(201);
    const printer: NamedRow = await created.json();
    try {
      // Set up stable telemetry through the local test emulator only.
      const started = await adminApi.post(`${emulator}/printer/print/start`, {
        params: { filename: "demo.gcode" },
      });
      expect(started.ok()).toBe(true);
      expect((await adminApi.post(`${emulator}/printer/print/pause`)).ok()).toBe(true);
      await expect
        .poll(async () => {
          const response = await adminApi.get("/api/v1/fleet/overview");
          expect(response.ok()).toBe(true);
          const { attention }: { attention: { kind: string; printer: NamedRow | null }[] } =
            await response.json();
          return attention.find((row) => row.printer?.id === printer.id)?.kind;
        })
        .toBe("paused");
      await use(printer);
    } finally {
      try {
        expect((await adminApi.post(`${emulator}/printer/print/cancel`)).ok()).toBe(true);
        const reset = await adminApi.post(`${emulator}/printer/gcode/script`, {
          params: { script: "SDCARD_RESET_FILE" },
        });
        expect(reset.ok()).toBe(true);
      } finally {
        expect((await adminApi.delete(`/api/v1/printers/${printer.id}`)).status()).toBe(204);
      }
    }
  },
});

async function signIn(page: Page, credentials = ADMIN) {
  await expect(page.getByRole("heading", { name: "Welcome back", exact: true })).toBeVisible();
  await page.getByLabel("Username", { exact: true }).fill(credentials.username);
  await page.getByLabel("Password", { exact: true }).fill(credentials.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).not.toHaveURL((url) => url.pathname === "/login");
}

async function signOut(page: Page) {
  await page.getByRole("button", { name: "My workspace", exact: true }).click();
  await page.getByRole("menuitem", { name: "Log out", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Welcome back", exact: true })).toBeVisible();
}

async function seedInteractiveSession(source: Page, destination: Page, baseURL: string) {
  const identity = await source.request.get("/api/v1/auth/me");
  expect(identity.ok()).toBe(true);
  const { cookies } = await source.context().storageState();
  await destination.context().setStorageState({
    cookies,
    origins: [
      {
        origin: new URL(baseURL).origin,
        localStorage: [{ name: "printstash.user", value: await identity.text() }],
      },
    ],
  });
}

async function discardBrowserSession(page: Page) {
  // Keep the device preference but avoid revoking the suite's seeded admin token.
  await page.context().clearCookies({ name: "printstash_session" });
  await page.evaluate(() => localStorage.removeItem("printstash.user"));
}

function startupPicker(page: Page) {
  return page.getByRole("combobox", { name: "On startup", exact: true });
}

async function optIntoHome(page: Page) {
  await page.goto(designSettings);
  await collapseNavigationSidebar(page);
  await startupPicker(page).selectOption({ label: "Home" });
  await expect(startupPicker(page)).toHaveValue("/home");
}

async function expectHome(page: Page) {
  // Home greets the account by name at the viewer's time of day.
  await expect(
    page.getByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening), / }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Toggle sidebar", exact: true })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await collapseNavigationSidebar(page);
}

async function withPrivateModel(
  page: Page,
  adminApi: APIRequestContext,
  exercise: (fixture: LibraryFixture) => Promise<void>,
) {
  const stamp = Date.now();
  const modelName = `Home model ${stamp}`;
  const created = await adminApi.post("/api/v1/collections", {
    data: { name: `Home collection ${stamp}` },
  });
  expect(created.status()).toBe(201);
  const collection: LibraryFixture["collection"] = await created.json();
  let modelId: number | undefined;
  try {
    const accepted = await page.request.post("/api/v1/ingest/model", {
      multipart: {
        file: {
          name: `${modelName}.stl`,
          mimeType: "model/stl",
          buffer: Buffer.from(stlFor(modelName)),
        },
        model_name: modelName,
        collection: collection.path,
      },
    });
    await completedJob(page, accepted);
    const { job_id }: { job_id: string } = await accepted.json();
    const job = await page.request.get(`/api/v1/jobs/${job_id}`);
    expect(job.ok()).toBe(true);
    const { model_id }: { model_id: number | null } = await job.json();
    if (model_id === null || !Number.isSafeInteger(model_id) || model_id <= 0)
      throw new Error(`Ingestion job ${job_id} did not report a positive Model ID`);
    modelId = model_id;
    await exercise({ collection, model: { id: modelId, name: modelName } });
  } finally {
    expect(
      (await adminApi.delete(`/api/v1/collections/${collection.id}?recursive=true`)).status(),
    ).toBe(204);
    if (modelId !== undefined)
      expect((await adminApi.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBe(true);
  }
}

function scopedLibrary(collection: LibraryFixture["collection"]) {
  const params = new URLSearchParams({
    c: collection.path,
    cid: String(collection.id),
    type: "all",
    sort: "name-asc",
    scope: "here",
  });
  return `/?${params}`;
}

test.describe("Workshop Home", () => {
  test("confirms an assistant startup link only for the intended account", async ({
    interactivePage: page,
  }, testInfo) => {
    await page.goto("/login");
    await signIn(page);
    await expectHome(page);
    const me = await page.request.get("/api/v1/auth/me");
    expect(me.ok()).toBe(true);
    const { id }: { id: number } = await me.json();
    const link = `${designSettings}&startup=gallery&account=${id}`;
    await page.goto(`${designSettings}&startup=gallery&account=${id + 1}`);
    await expect(page.getByText("This startup link is for a different account.")).toBeVisible();
    await expect(startupPicker(page)).toHaveValue("/home");
    await page.goto(link);
    const dialog = page.getByRole("dialog", { name: "On startup" });
    await expect(
      dialog.getByText("Open Library by default for this account in this browser?"),
    ).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("startup-confirmation.png") });
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(page).toHaveURL(designSettings);
    await expect(startupPicker(page)).toHaveValue("/home");
    await page.goto(link);
    await dialog.getByRole("button", { name: "Apply" }).click();
    await expect(page).toHaveURL(designSettings);
    await expect(startupPicker(page)).toHaveValue("/");
    await page.goto("/");
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
    await page.goto(`${designSettings}&startup=home&account=${id}`);
    await dialog.getByRole("button", { name: "Apply" }).click();
    await expect(page).toHaveURL(designSettings);
    await page.goto("/");
    await expectHome(page);
  });

  test("opens Home by default across sign-ins", async ({ interactivePage: page }) => {
    await page.goto("/login");
    await signIn(page);
    await expect(page).toHaveURL(/\/home$/);
    await collapseNavigationSidebar(page);
    await expectHome(page);
    await page.goto("/");
    await expect(page).toHaveURL(/\/home$/);
    await expectHome(page);
    await page.reload();
    await expectHome(page);

    const libraryShortcut = page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("link", { name: "Library", exact: true });
    const [libraryTab] = await Promise.all([
      page.context().waitForEvent("page"),
      libraryShortcut.click({ button: "middle" }),
    ]);
    try {
      const upload = libraryTab.getByRole("button", { name: "Upload", exact: true });
      await expect(libraryTab).toHaveURL((url) => url.pathname === "/");
      await collapseNavigationSidebar(libraryTab);
      await expect(upload).toBeVisible();
      await libraryTab.reload();
      await expect(libraryTab).toHaveURL((url) => url.pathname === "/");
      await expect(upload).toBeVisible();
      await expect(page).toHaveURL(/\/home$/);
    } finally {
      await libraryTab.close();
    }

    await discardBrowserSession(page);
    await page.goto("/login");
    await signIn(page);
    await expect(page).toHaveURL(/\/home$/);
    await expectHome(page);
    await page.goto(designSettings);
    await expect(startupPicker(page)).toHaveValue("/home");
  });

  test("preserves explicit Library navigation with Home selected", async ({
    page: seededPage,
    interactivePage: page,
    adminApi,
    baseURL,
  }) => {
    if (!baseURL) throw new Error("The real browser suite must provide a baseURL");
    await seedInteractiveSession(seededPage, page, baseURL);
    await optIntoHome(page);

    await withPrivateModel(page, adminApi, async ({ collection, model }) => {
      await discardBrowserSession(page);
      await page.goto(scopedLibrary(collection));
      await expect(page.getByRole("heading", { name: "Welcome back", exact: true })).toBeVisible();
      await signIn(page);
      await collapseNavigationSidebar(page);
      await expect(page).toHaveURL(
        (url) =>
          url.pathname === "/" &&
          url.searchParams.get("c") === collection.path &&
          url.searchParams.get("sort") === "name-asc" &&
          url.searchParams.get("scope") === "here",
      );
      await expect(modelCard(page, model.name)).toBeVisible();
      const libraryUrl = page.url();
      await openModelPage(page, model.name);
      await expect(page.getByRole("heading", { name: model.name, exact: true })).toBeVisible();
      await page.getByRole("link", { name: "Back", exact: true }).click();
      await expect(page).toHaveURL(libraryUrl);
      await expect(modelCard(page, model.name)).toBeVisible();

      await page.goto("/home");
      await expectHome(page);
      const main = page.getByRole("main");
      const modelLink = main
        .getByRole("region", { name: "Models", exact: true })
        .getByRole("link", { name: model.name });
      await modelLink.click();
      await expect(page).toHaveURL((url) => url.pathname === `/models/${model.id}`);
      await page.goBack();
      await expectHome(page);
      await page.setViewportSize(PIXEL_9.viewport);
      await main
        .getByRole("region", { name: "Continue", exact: true })
        .getByRole("link", { name: collection.name })
        .click();
      await expect(page).toHaveURL(
        (url) => url.pathname === "/" && url.searchParams.get("c") === collection.path,
      );
      await expect(modelCard(page, model.name)).toBeVisible();

      await page.setViewportSize(DESKTOP_CHROMIUM.viewport);
      await page.goBack();
      await expectHome(page);
      await page
        .getByRole("navigation", { name: "Navigation", exact: true })
        .getByRole("link", { name: "Library", exact: true })
        .click();
      await expect(page).toHaveURL((url) => url.pathname === "/");
      await page.reload();
      await expect(page).toHaveURL((url) => url.pathname === "/");
      await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();

      await discardBrowserSession(page);
      await page.goto(`/models/${model.id}`);
      await signIn(page);
      await expect(page).toHaveURL((url) => url.pathname === `/models/${model.id}`);
      await expect(page.getByRole("heading", { name: model.name, exact: true })).toBeVisible();
    });
  });

  test.describe("with a current session", () => {
    test("opens a paused printer with the keyboard without sending commands", async ({
      page,
      pausedPrinter,
    }) => {
      const attemptedWrites: string[] = [];
      await page.route("**/api/v1/**", async (route) => {
        const request = route.request();
        const method = request.method();
        const path = new URL(request.url()).pathname;
        // These POSTs issue short-lived credentials for read-only telemetry streams.
        const readTicket =
          method === "POST" &&
          (path === "/api/v1/events/ticket" ||
            path === `/api/v1/printers/${pausedPrinter.id}/ws-ticket`);
        if (["GET", "HEAD", "OPTIONS"].includes(method) || readTicket) {
          await route.fallback();
          return;
        }
        attemptedWrites.push(`${method} ${path}`);
        await route.abort();
      });
      await page.goto("/home");
      await expectHome(page);
      const attention = page.getByRole("region", { name: "Requires attention", exact: true });
      const row = attention.getByRole("link", { name: new RegExp(pausedPrinter.name) });
      await row.focus();
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Tab");
      await expect(row).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL((url) => url.pathname === `/printers/${pausedPrinter.id}`);
      await expect(
        page.getByRole("heading", { name: pausedPrinter.name, exact: true }),
      ).toBeVisible();
      expect(attemptedWrites).toEqual([]);
    });
  });

  test("keeps widgets added from the dialog on Home", async ({
    interactivePage: page,
    adminApi,
  }) => {
    try {
      await page.goto("/login");
      await signIn(page);
      await page.goto("/home");
      await expectHome(page);
      await page.getByRole("button", { name: "Customize", exact: true }).click();
      await page.getByRole("button", { name: "Add widget", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Add widgets" });
      await dialog.getByRole("button", { name: /^Workshop/ }).click();
      await dialog.getByRole("checkbox", { name: "Clock", exact: true }).check();
      await dialog.getByRole("checkbox", { name: "System load", exact: true }).check();
      await dialog.getByRole("button", { name: "Add 2 widgets", exact: true }).click();
      await expect(dialog).toHaveCount(0);
      await page.getByRole("button", { name: "Done", exact: true }).click();
      await expect(page.getByRole("button", { name: "Customize", exact: true })).toBeVisible();

      // The arrangement is the account's: it comes back from the server on the next visit.
      await page.reload();
      const main = page.getByRole("main");
      await expect(main.getByRole("region", { name: "Clock", exact: true })).toBeVisible();
      const load = main.getByRole("region", { name: "System load", exact: true });
      await expect(load.getByText("Processor load", { exact: true })).toBeVisible();
      await expect(load.getByText("Memory", { exact: true })).toBeVisible();
    } finally {
      expect((await adminApi.delete("/api/v1/home/layout")).ok()).toBe(true);
    }
  });

  test("keeps a layout from an assistant link once it is confirmed", async ({
    interactivePage: page,
    adminApi,
  }, testInfo) => {
    try {
      await page.goto("/login");
      await signIn(page);
      await expectHome(page);
      const { id }: { id: number } = await (await page.request.get("/api/v1/auth/me")).json();
      await page.goto(`/home?layout=clock-0-0-3-2&account=${id}`);
      await collapseNavigationSidebar(page);
      await page.getByRole("dialog").getByRole("button", { name: "Preview" }).click();
      await expect(page.getByRole("button", { name: "Move Clock", exact: true })).toBeVisible();
      await expect(page).toHaveURL(/\/home$/);
      await page.screenshot({ path: testInfo.outputPath("layout-preview.png") });
      await page.getByRole("button", { name: "Done", exact: true }).click();
      await expect(page.getByRole("button", { name: "Customize", exact: true })).toBeVisible();

      await page.reload();
      const widgets = page.getByRole("main").getByRole("region");
      await expect(widgets.and(page.getByRole("region", { name: "Clock" }))).toBeVisible();
      expect(await (await page.request.get("/api/v1/home/layout")).json()).toMatchObject({
        widgets: [{ widget: "clock", x: 0, y: 0, w: 3, h: 2 }],
        customized: true,
      });
    } finally {
      expect((await adminApi.delete("/api/v1/home/layout")).ok()).toBe(true);
    }
  });

  test("isolates Home between accounts sharing a browser", async ({
    interactivePage: page,
    adminApi,
    pausedPrinter,
  }) => {
    const stamp = Date.now();
    const username = `home-member-${stamp}`;
    const switchingAdmin = { username: `home-admin-${stamp}`, password: memberPassword };
    const created = await adminApi.post("/api/v1/admin/users", {
      data: { username, password: memberPassword },
    });
    expect(created.status()).toBe(201);
    const { id }: { id: number } = await created.json();
    let switchingAdminId: number | undefined;
    try {
      const createdAdmin = await adminApi.post("/api/v1/admin/users", { data: switchingAdmin });
      expect(createdAdmin.status()).toBe(201);
      const { id: disposableId }: { id: number } = await createdAdmin.json();
      switchingAdminId = disposableId;
      const promoted = await adminApi.patch(`/api/v1/admin/users/${switchingAdminId}`, {
        data: { is_superuser: true },
      });
      expect(promoted.ok()).toBe(true);
      await page.goto("/login");
      await signIn(page, switchingAdmin);
      await optIntoHome(page);
      await withPrivateModel(page, adminApi, async ({ collection, model }) => {
        await page.goto(scopedLibrary(collection));
        await collapseNavigationSidebar(page);
        await expect(modelCard(page, model.name)).toBeVisible();
        await page.goto("/home");
        await expectHome(page);
        const main = page.getByRole("main");
        await expect(
          main
            .getByRole("region", { name: "Continue", exact: true })
            .getByRole("link", { name: collection.name }),
        ).toBeVisible();
        await expect(
          main
            .getByRole("region", { name: "Models", exact: true })
            .getByRole("link", { name: model.name }),
        ).toBeVisible();
        await expect(
          main
            .getByRole("region", { name: "Requires attention", exact: true })
            .getByRole("link", { name: new RegExp(pausedPrinter.name) }),
        ).toBeVisible();

        await signOut(page);
        await signIn(page, { username, password: memberPassword });
        await expect(page).toHaveURL(/\/home$/);
        await collapseNavigationSidebar(page);
        await expectHome(page);
        // Nothing is shared with the new member, so Home says so instead of an empty list.
        await expect(
          main
            .getByRole("region", { name: "Welcome to PrintStash", exact: true })
            .getByText(
              "Nothing is shared with you yet. Ask an administrator for access to a collection.",
              { exact: true },
            ),
        ).toBeVisible();
        const attention = main.getByRole("region", { name: "Requires attention" });
        await expect(attention.getByText("Nothing needs your attention.")).toBeVisible();
        await expect(attention.getByRole("link")).toHaveCount(0);
        await page.setViewportSize(PIXEL_9.viewport);
        await expect(page.getByRole("link", { name: "Home", exact: true })).toHaveAttribute(
          "aria-current",
          "page",
        );
        for (const hidden of [collection.name, model.name, pausedPrinter.name]) {
          await expect(page.getByText(hidden, { exact: false })).toHaveCount(0);
        }
        await expect(page.getByText("No printers are shared with you.")).toBeVisible();
        await expect(page.getByRole("link", { name: "Printers", exact: true })).toHaveCount(0);
        await expect(
          page
            .getByRole("navigation", { name: "Navigation", exact: true })
            .getByRole("link", { name: "Library", exact: true }),
        ).toBeVisible();
        await page.setViewportSize(DESKTOP_CHROMIUM.viewport);
        await page.goto(designSettings);
        await collapseNavigationSidebar(page);
        await expect(startupPicker(page)).toHaveValue("/home");
        const brand = page
          .getByRole("navigation", { name: "Navigation", exact: true })
          .getByRole("link", { name: "PrintStash", exact: true });
        await expect(brand).toBeVisible();
        await expect(brand).not.toHaveAttribute("href", new RegExp(collection.path));
        await expect(page.locator(`a[href*="${collection.path}"]`)).toHaveCount(0);
        await expect(page.getByText(collection.name, { exact: false })).toHaveCount(0);
        await expect(page).not.toHaveTitle(new RegExp(collection.name));
      });
    } finally {
      try {
        if (switchingAdminId !== undefined)
          expect(
            (await adminApi.delete(`/api/v1/admin/users/${switchingAdminId}?remove=true`)).status(),
          ).toBe(204);
      } finally {
        expect((await adminApi.delete(`/api/v1/admin/users/${id}?remove=true`)).status()).toBe(204);
      }
    }
  });
});
