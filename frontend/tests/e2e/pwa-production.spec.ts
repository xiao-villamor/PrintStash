/** Verifies production worker delivery and private-cache isolation through real browser requests. */
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import type { Server } from "node:http";

import { resetMockApiState, startMockApi } from "./mock-api";

const apiPort = Number(process.env.PLAYWRIGHT_API_PORT ?? 4210);
let api: Server;

// First installation claims the page without discarding the user's current view.
async function openControlledApplication(page: Page): Promise<void> {
  await page.goto("/");
  await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller));
  await page.waitForLoadState("load");
}

async function cachedPaths(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const names = await caches.keys();
    const requests = await Promise.all(names.map(async (name) => (await caches.open(name)).keys()));
    return requests.flat().map((request) => new URL(request.url).pathname);
  });
}

async function expectNoPrivateCacheEntries(page: Page): Promise<void> {
  const paths = await cachedPaths(page);
  // A positive shell entry prevents an empty/uninstalled cache from passing.
  expect(paths).toContain("/theme-bootstrap.js");
  expect(paths.filter((path) => path.startsWith("/api/"))).toEqual([]);
}

test.beforeAll(async () => {
  api = await startMockApi(apiPort);
});

test.afterAll(async () => {
  await new Promise<void>((resolve, reject) => {
    api.close((error) => (error ? reject(error) : resolve()));
  });
});

test.beforeEach(async ({ page, context, request, baseURL }) => {
  resetMockApiState();
  if (!baseURL) throw new Error("The production PWA suite requires a base URL");
  const response = await request.get(`http://127.0.0.1:${apiPort}/api/v1/auth/me`);
  expect(response.ok()).toBe(true);
  const storedUser = await response.text();
  await context.addCookies([
    { name: "printstash_session", value: "pwa-test-session", url: baseURL, sameSite: "Strict" },
  ]);
  await page.addInitScript((user) => {
    localStorage.setItem("printstash.user", user);
    localStorage.setItem("printstash.locale", "en");
  }, storedUser);
});

test.describe("production PWA cache contracts", () => {
  test("automatically controls the production application", async ({ page, baseURL }) => {
    const documents: string[] = [];
    page.on("request", (request) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame())
        documents.push(request.url());
    });
    await openControlledApplication(page);
    expect(documents).toHaveLength(1);
    expect(
      await page.evaluate(() =>
        performance
          .getEntriesByType("navigation")
          .map((entry) => (entry instanceof PerformanceNavigationTiming ? entry.type : null)),
      ),
    ).toEqual(["navigate"]);

    await expect(page.locator('script[type="module"][src^="/assets/"]')).toHaveAttribute(
      "src",
      /\/assets\/index-[^/]+\.js$/,
    );
    const worker = await page.evaluate(async () => {
      const registration = await navigator.serviceWorker.getRegistration("/");
      return {
        scriptURL: navigator.serviceWorker.controller?.scriptURL,
        state: registration?.active?.state,
        scope: registration?.scope,
      };
    });
    expect(worker).toEqual({
      scriptURL: new URL("/sw.js", baseURL).href,
      state: "activated",
      scope: new URL("/", baseURL).href,
    });
    await expectNoPrivateCacheEntries(page);
  });

  test("reloads once when replacing an installed worker", async ({ page }) => {
    await page.goto("/offline.html");
    await page.evaluate(async () => {
      await navigator.serviceWorker.register("/api/v1/pwa-old-worker.js", { scope: "/" });
      await navigator.serviceWorker.ready;
    });
    await page.waitForFunction(() =>
      navigator.serviceWorker.controller?.scriptURL.endsWith("/pwa-old-worker.js"),
    );
    let documents = 0;
    page.on("request", (request) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documents++;
    });
    await page.goto("/");
    await page.waitForFunction(
      () =>
        navigator.serviceWorker.controller?.scriptURL.endsWith("/sw.js") &&
        performance
          .getEntriesByType("navigation")
          .some((entry) => entry instanceof PerformanceNavigationTiming && entry.type === "reload"),
    );
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    expect(documents).toBe(2);
  });

  test("excludes private JSON responses from worker caches", async ({ page, baseURL }) => {
    await openControlledApplication(page);
    const response = await page.evaluate(async () => {
      const result = await fetch("/api/v1/auth/me", { cache: "no-store", credentials: "include" });
      return {
        status: result.status,
        url: result.url,
        contentType: result.headers.get("content-type"),
        body: await result.text(),
      };
    });
    expect(response.status).toBe(200);
    expect(response.url).toBe(new URL("/api/v1/auth/me", baseURL).href);
    expect(response.contentType).toContain("application/json");
    expect(response.body).toContain('"username":"tester"');
    await expectNoPrivateCacheEntries(page);
  });

  test("excludes private image bytes from worker caches", async ({ page, baseURL }) => {
    await openControlledApplication(page);
    const response = await page.evaluate(async () => {
      const result = await fetch("/api/v1/files/1/thumbnail", {
        cache: "no-store",
        credentials: "include",
      });
      const bytes = new Uint8Array(await result.arrayBuffer());
      return {
        status: result.status,
        url: result.url,
        contentType: result.headers.get("content-type"),
        signature: Array.from(bytes.slice(0, 8)),
      };
    });
    expect(response.status).toBe(200);
    expect(response.url).toBe(new URL("/api/v1/files/1/thumbnail", baseURL).href);
    expect(response.contentType).toBe("image/png");
    expect(response.signature).toEqual([137, 80, 78, 71, 13, 10, 26, 10]);
    await expectNoPrivateCacheEntries(page);
  });

  for (const path of ["/api/v1/auth/me", "/api/v1/files/1/thumbnail"]) {
    test(`refuses offline replay of private responses: ${path}`, async ({ page, context }) => {
      await openControlledApplication(page);
      const status = await page.evaluate(async (url) => {
        const response = await fetch(url, { cache: "no-store", credentials: "include" });
        await response.arrayBuffer();
        return response.status;
      }, path);
      expect(status).toBe(200);
      await expectNoPrivateCacheEntries(page);

      await context.setOffline(true);
      try {
        const rejected = await page.evaluate(async (url) => {
          try {
            const response = await fetch(url, { cache: "no-store", credentials: "include" });
            await response.arrayBuffer();
            return false;
          } catch {
            return true;
          }
        }, path);
        expect(rejected).toBe(true);
        await expectNoPrivateCacheEntries(page);
      } finally {
        await context.setOffline(false);
      }
    });
  }

  test("reuses an HTTP-cached bundle without Cache Storage", async ({ page, context }) => {
    await openControlledApplication(page);
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    const asset = await page.locator('script[type="module"][src^="/assets/"]').getAttribute("src");
    if (!asset) throw new Error("Missing production bundle");
    // Warm this exact request through the active worker before testing reuse.
    await page.evaluate(async (url) => {
      const response = await fetch(url);
      await response.arrayBuffer();
    }, asset);
    await context.serviceWorkers()[0].evaluate(() => {
      caches.open = async () => {
        throw new DOMException("Storage unavailable", "SecurityError");
      };
    });
    await context.setOffline(true);
    try {
      const result = await page.evaluate(async (url) => {
        const response = await fetch(url, { cache: "reload" });
        return { status: response.status, bytes: (await response.arrayBuffer()).byteLength };
      }, asset);
      expect(result.status).toBe(200);
      expect(result.bytes).toBeGreaterThan(0);
    } finally {
      await context.setOffline(false);
    }
  });

  test("delivers bootstrap when cache storage rejects", async ({ page, context }) => {
    await openControlledApplication(page);
    const worker = context.serviceWorkers()[0];
    await worker.evaluate(() => {
      caches.open = async () => {
        throw new DOMException("Storage unavailable", "SecurityError");
      };
    });

    const response = await page.goto("/settings");

    expect(response?.status()).toBe(200);
    await expect(
      page.getByRole("heading", { name: "Settings", exact: true, level: 1 }),
    ).toBeVisible();
  });

  test("follows MCP authorization redirects under the worker", async ({ page }) => {
    await openControlledApplication(page);

    const response = await page.goto(
      "/authorize?response_type=code&client_id=https%3A%2F%2Fclient.test",
    );

    const hops: string[] = [];
    for (let request = response?.request() ?? null; request; request = request.redirectedFrom())
      hops.unshift(new URL(request.url()).pathname);
    expect(hops).toEqual(["/authorize", "/mcp/consent/pwa-consent", "/login"]);
    expect(response?.url()).toBe(new URL("/login?mcp_request=pwa-consent", page.url()).href);
  });

  test("shows a server-rendered error page as sent", async ({ page }) => {
    await openControlledApplication(page);

    const response = await page.goto("/mcp/consent/expired");

    expect(response?.status()).toBe(400);
    await expect(page.getByRole("heading", { name: "Request expired", level: 1 })).toBeVisible();
    expect(await cachedPaths(page)).not.toContain("/mcp/consent/expired");
  });

  test("falls back to the cached shell for an offline navigation", async ({ page, context }) => {
    await openControlledApplication(page);
    await context.setOffline(true);
    try {
      const response = await page.goto("/settings");

      expect(response?.status()).toBe(200);
      expect(await response?.text()).toContain('<div id="root">');
    } finally {
      await context.setOffline(false);
    }
  });

  test("delivers the production bootstrap offline", async ({ page, context }) => {
    await openControlledApplication(page);
    await expectNoPrivateCacheEntries(page);
    await context.setOffline(true);
    try {
      const response = await page.evaluate(async () => {
        const result = await fetch("/theme-bootstrap.js", { cache: "no-store" });
        return { status: result.status, body: await result.text() };
      });
      expect(response.status).toBe(200);
      expect(response.body).toContain('document.documentElement.classList.toggle("dark"');
      expect(response.body).toContain('localStorage.getItem("printstash.theme")');
    } finally {
      await context.setOffline(false);
    }
  });
});

test.describe("production locale delivery", () => {
  for (const { locale, other, heading } of [
    { locale: "en", other: "es", heading: "Library" },
    { locale: "es", other: "en", heading: "Biblioteca" },
  ] as const) {
    test(`fetches only the ${locale} catalog to start in ${locale}`, async ({ page }) => {
      const catalogs: string[] = [];
      page.on("request", (request) => {
        const match = /\/assets\/(en|es)-[^/]+\.js$/.exec(new URL(request.url()).pathname);
        if (match) catalogs.push(match[1]);
      });
      await page.addInitScript((value) => localStorage.setItem("printstash.locale", value), locale);

      await page.goto("/");
      await expect(
        page.getByRole("heading", { name: heading, level: 1, exact: true }),
      ).toBeVisible();
      await page.waitForLoadState("networkidle");

      expect(catalogs).toContain(locale);
      expect(catalogs).not.toContain(other);
    });
  }
});

test.describe("production route recovery", () => {
  test.use({ serviceWorkers: "block" });

  test("recovers a persistently missing route through explicit reload", async ({
    page,
    context,
  }) => {
    let documents = 0;
    page.on("request", (request) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documents += 1;
    });
    await context.route(/\/assets\/settings-[^/]+\.js$/, (route) =>
      route.fulfill({ status: 404, body: "Missing deployed chunk" }),
    );

    await page.goto("/settings");

    await expect(page.getByRole("heading", { name: "Page unavailable" })).toBeVisible();
    expect(documents).toBe(2);
    await expect(page.getByRole("button", { name: "Reload page" })).toBeVisible();
    await context.unroute(/\/assets\/settings-[^/]+\.js$/);
    await page.getByRole("button", { name: "Reload page" }).click();
    await expect(
      page.getByRole("heading", { name: "Settings", exact: true, level: 1 }),
    ).toBeVisible();
    expect(documents).toBe(3);
  });
});

async function stopServer(context: BrowserContext, status: 502 | null): Promise<() => void> {
  let stopped = true;
  await context.route(
    (url) => url.pathname.startsWith("/api/"),
    (route) => {
      if (!stopped) return route.fallback();
      if (status === null) return route.abort("connectionrefused");
      return route.fulfill({ status, contentType: "text/html", body: "<h1>Bad Gateway</h1>" });
    },
  );
  return () => {
    stopped = false;
  };
}

test.describe("production read recovery", () => {
  test.use({ serviceWorkers: "block" });

  for (const { outage, status } of [
    { outage: "connections are refused", status: null },
    { outage: "the proxy answers 502", status: 502 },
  ] as const) {
    test(`completes the Library after ${outage} while it loads`, async ({ page, context }) => {
      const startServer = await stopServer(context, status);
      const main = page.getByRole("main");
      await page.goto("/");
      await expect(main.getByText("Could not load Models.")).toBeVisible();
      await expect(main.getByRole("button", { name: "Retry" }).first()).toBeVisible();

      startServer();

      await expect(
        main.getByRole("link", { name: /skadis_kitchen-roll_screw/ }).first(),
      ).toBeVisible({ timeout: 20_000 });
      await expect(main.getByText("Could not load Models.")).toHaveCount(0);
    });
  }
});

test.describe("production startup recovery", () => {
  test.use({ serviceWorkers: "block" });

  test("opens by itself after the connection drops while the code downloads", async ({
    page,
    context,
  }) => {
    let connected = false;
    await context.route(/\/(assets\/.*\.js|api\/.*)$/, (route) =>
      connected ? route.fallback() : route.abort("connectionrefused"),
    );

    await page.goto("/");

    await expect(page.getByText("Cannot reach PrintStash. Trying again…")).toBeVisible();
    connected = true;
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
  });

  test("explains a start that keeps failing without reloading forever", async ({
    page,
    context,
  }) => {
    let documents = 0;
    page.on("request", (request) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documents += 1;
    });
    await context.route(/\/assets\/index-[^/]+\.js$/, (route) =>
      route.fulfill({ status: 404, body: "Missing deployed entry" }),
    );

    await page.goto("/");

    await expect(page.getByText(/^Something went wrong in this browser tab/)).toBeVisible();
    expect(documents).toBe(2);
    await context.unroute(/\/assets\/index-[^/]+\.js$/);
    await page.getByRole("link", { name: "Reload page" }).click();
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
  });

  test("offers a reload when even the recovery script is lost", async ({ page, context }) => {
    await context.route(/\/(theme-bootstrap|assets\/index-[^/]+)\.js$/, (route) =>
      route.abort("connectionrefused"),
    );

    await page.goto("/");
    await page.waitForLoadState("load");
    const reload = page.getByRole("link", { name: "Reload page" });
    await expect(reload).toBeHidden();
    await expect(page.getByText(/^Something went wrong in this browser tab/)).toBeVisible({
      timeout: 15_000,
    });

    await context.unroute(/\/(theme-bootstrap|assets\/index-[^/]+)\.js$/);
    await reload.click();
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
  });
});
