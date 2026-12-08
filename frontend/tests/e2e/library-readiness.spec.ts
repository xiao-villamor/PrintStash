/** Diagnostic fault injection verifies readiness; acceptance timings use real API responses. */
import { writeFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { useMockApi } from "./_setup";
import {
  currentNavigationStart,
  installObserver,
  observeInteraction,
  openAvailableLibraryTree,
} from "../../scripts/library-performance/observer.mjs";
import { aSearchResult, searchResponse } from "../../src/test-support/search";
import { aCollectionNode, aModelListItem, aOutlinerModel } from "../../src/test-support/factories";

declare global {
  interface Window {
    libraryObservation: { started: number; complete: number | null; errors: string[] };
    releaseReadinessDecode: () => void;
    currentNavigationStart: () => PerformanceMark | null;
    completedDrawer: { left: number; running: number } | null;
  }
}

useMockApi();
test.beforeEach(async ({ page }) => {
  await page.addInitScript(`window.currentNavigationStart = ${currentNavigationStart.toString()}`);
});

test.afterEach(async ({ page }, info) => {
  if (info.status === info.expectedStatus) return;
  const state = await page.evaluate(() => ({
    history: history.state,
    marks: performance
      .getEntriesByType("mark")
      .filter((entry): entry is PerformanceMark => entry instanceof PerformanceMark)
      .map((entry) => ({ ...entry.toJSON(), detail: entry.detail })),
    images: [...document.querySelectorAll("[data-library-thumbnail]")].map((node) => ({
      state: node.getAttribute("data-library-thumbnail"),
      complete: node.querySelector("img")?.complete,
      width: node.querySelector("img")?.naturalWidth,
    })),
  }));
  const path = info.outputPath("readiness-state.json");
  await writeFile(path, JSON.stringify(state, null, 2));
  await info.attach("readiness-state", { path, contentType: "application/json" });
});

async function phases(page: Page, phase: string) {
  return page.evaluate((name) => {
    const start = window.currentNavigationStart();
    return start
      ? performance
          .getEntriesByName(start.name.replace(/start$/, name))
          .map((entry) => entry.startTime)
      : [];
  }, phase);
}

test.describe("Library readiness", () => {
  test("opens the mobile collection tree from the shared header", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/?c=maraio");
    await expect(page.getByRole("heading", { name: "maraio", exact: true })).toBeVisible();
    const toggle = page
      .locator("header")
      .getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect((await toggle.boundingBox())!.x).toBe(8);
    await toggle.click();
    const tree = page.getByRole("dialog", { name: "Library", exact: true });
    await expect(tree.getByRole("treeitem", { name: "maraio", exact: true })).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("Escape");
    await expect(tree).toBeHidden();
    await expect(toggle).toBeFocused();
  });

  test("opens only an immediately usable mobile tree control", async ({ page }) => {
    await page.setContent(`<main>
      <button style="display:none">Filters</button>
      <button id="visible-filter" disabled onclick="this.dataset.clicked='yes'">Filters</button>
      <div id="cover" style="position:fixed;inset:0;background:white"></div>
    </main>`);
    expect(await page.evaluate(openAvailableLibraryTree)).toBe(false);
    await page.locator("#visible-filter").evaluate((node) => node.removeAttribute("disabled"));
    expect(await page.evaluate(openAvailableLibraryTree)).toBe(false);
    await page.locator("#cover").evaluate((node) => node.remove());
    expect(await page.evaluate(openAvailableLibraryTree)).toBe(true);
    await expect(page.locator("#visible-filter")).toHaveAttribute("data-clicked", "yes");
    await expect(page.locator("button").first()).not.toHaveAttribute("data-clicked", "yes");
  });

  test("does not substitute model filters for an unavailable collection toggle", async ({
    page,
  }) => {
    await page.setContent(
      `<header><button aria-label="Toggle sidebar" disabled onclick="this.dataset.clicked='yes'">Collections</button></header><main><button onclick="this.dataset.clicked='yes'">Filters</button></main>`,
    );
    expect(await page.evaluate(openAvailableLibraryTree)).toBe(false);
    await expect(page.getByRole("button", { name: "Filters", exact: true })).not.toHaveAttribute(
      "data-clicked",
      "yes",
    );
    await page
      .getByRole("button", { name: "Toggle sidebar", exact: true })
      .evaluate((button: HTMLButtonElement) => {
        button.disabled = false;
      });
    expect(await page.evaluate(openAvailableLibraryTree)).toBe(true);
    await expect(page.getByRole("button", { name: "Toggle sidebar", exact: true })).toHaveAttribute(
      "data-clicked",
      "yes",
    );
  });

  test("selects committed navigation instead of preparation order", async ({ page }) => {
    await page.route("**/", (route) =>
      route.fulfill({ contentType: "text/html", body: "<main>Ready</main>" }),
    );
    await page.goto("/");
    await page.evaluate(() => {
      history.replaceState({ __TSR_key: "destination" }, "");
      performance.mark("printstash:navigation:3:start");
      performance.mark("printstash:navigation:4:start");
      performance.mark("printstash:navigation:current", {
        detail: { navigation: 4, historyKey: "previous", active: true },
      });
      performance.mark("printstash:navigation:current", {
        detail: { navigation: 3, historyKey: "destination", active: true },
      });
    });
    expect(await page.evaluate(`(${currentNavigationStart.toString()})()?.name`)).toBe(
      "printstash:navigation:3:start",
    );
    await page.evaluate(() => history.replaceState({ __TSR_key: "next" }, ""));
    expect(await page.evaluate(currentNavigationStart)).toBeNull();
    await page.evaluate(() => {
      history.replaceState({ __TSR_key: "destination" }, "");
      performance.mark("printstash:navigation:current", {
        detail: { navigation: 3, historyKey: "destination", active: false },
      });
    });
    expect(await page.evaluate(currentNavigationStart)).toBeNull();
  });

  test("completes the committed mobile search destination", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/search?*", (route) =>
      route.fulfill({
        json: searchResponse({
          items: [
            aSearchResult({
              subject_type: "collection",
              subject_id: 1,
              name: "maraio",
              href: "/?c=maraio",
            }),
          ],
        }),
      }),
    );
    await page.goto("/?c=maraio");
    await page
      .locator("header")
      .getByRole("button", { name: "Toggle sidebar", exact: true })
      .click();
    await expect.poll(() => phases(page, "complete")).toHaveLength(1);
    await page.keyboard.press("Escape");
    await page.getByRole("dialog", { name: "Library", exact: true }).waitFor({ state: "hidden" });
    await page.keyboard.press("/");
    await page.getByRole("searchbox", { name: "Search library" }).fill("skadis");
    await expect(page).toHaveURL(/\/search\?q=skadis/);
    await page
      .getByRole("main")
      .getByRole("link", { name: /maraio/i })
      .click();
    await expect(page).toHaveURL(/c=maraio/);
    await page
      .locator("header")
      .getByRole("button", { name: "Toggle sidebar", exact: true })
      .click();
    await expect
      .poll(async () => {
        const name = await page.evaluate<string | null>(
          `(${currentNavigationStart.toString()})()?.name ?? null`,
        );
        if (!name) return false;
        return page.evaluate(
          (name) => performance.getEntriesByName(name.replace(/start$/, "complete")).length > 0,
          name,
        );
      })
      .toBe(true);
  });

  test("waits for the restored tree before completing", async ({ page }) => {
    const gate = Promise.withResolvers<void>();
    await page.addInitScript(() =>
      sessionStorage.setItem("ps-filter-expanded", JSON.stringify(["maraio"])),
    );
    await page.route("**/api/v1/outliner/restore", async (route) => {
      await gate.promise;
      await route.continue();
    });
    try {
      await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
      await expect.poll(() => phases(page, "cards")).toHaveLength(1);
      expect(await phases(page, "complete")).toEqual([]);
      const released = await page.evaluate(() => performance.now());
      gate.resolve();
      await expect(
        page.locator("aside").getByRole("treeitem", {
          name: "skadis_kitchen-roll_screw",
          exact: true,
        }),
      ).toBeVisible();
      await expect.poll(() => phases(page, "complete")).toHaveLength(1);
      expect((await phases(page, "complete"))[0]).toBeGreaterThan(released);
    } finally {
      gate.resolve();
    }
  });

  test("defers filter catalogs until the separate filter dialog opens", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() => {
      sessionStorage.setItem("ps-filter-expanded", "[]");
      const original = HTMLImageElement.prototype.decode;
      let release!: () => void;
      const pending = new Promise<void>((resolve) => {
        release = resolve;
      });
      Object.assign(window, { releaseReadinessDecode: release });
      HTMLImageElement.prototype.decode = async function () {
        await original.call(this);
        await pending;
      };
    });
    const nodes = Array.from({ length: 24 }, (_, index) => ({
      ...aCollectionNode({ id: index + 100, name: `Folder ${index}`, path: `folder-${index}` }),
      direct_entry_count: 0,
      subtree_entry_count: 0,
      visible_child_count: 0,
    }));
    const rootsGate = Promise.withResolvers<void>();
    await page.route("**/api/v1/outliner/collections?**", async (route) => {
      await rootsGate.promise;
      await route.fulfill({
        json: {
          items: nodes,
          next_cursor: null,
          parent_direct_entry_count: 0,
          revealed: null,
        },
      });
    });
    const catalogs: string[] = [];
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (["/api/v1/tags", "/api/v1/printers", "/api/v1/models/facets"].includes(url.pathname))
        catalogs.push(
          url.pathname === "/api/v1/models/facets" && url.searchParams.has("direct")
            ? `${url.pathname}?direct=true`
            : url.pathname,
        );
    });
    try {
      await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
      await page
        .locator("header")
        .getByRole("button", { name: "Toggle sidebar", exact: true })
        .click();
      const drawer = page.getByRole("dialog", { name: "Library", exact: true });
      await expect(drawer.getByRole("heading", { name: "Library", exact: true })).toBeVisible();
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      expect(catalogs).toEqual([]);
      rootsGate.resolve();
      await expect(drawer.getByRole("treeitem", { name: "Folder 0", exact: true })).toBeVisible();
      await expect.poll(() => phases(page, "tree")).toHaveLength(1);
      expect(await phases(page, "complete")).toEqual([]);
      expect(catalogs).toEqual([]);
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Filters", exact: true }).click();
      await expect(page.getByRole("dialog", { name: "Filter Models", exact: true })).toBeVisible();
      await expect
        .poll(() => [...catalogs].sort())
        .toEqual([
          "/api/v1/models/facets",
          "/api/v1/models/facets?direct=true",
          "/api/v1/printers",
          "/api/v1/tags",
        ]);
    } finally {
      rootsGate.resolve();
      await page.evaluate(() => window.releaseReadinessDecode());
    }
  });

  test("admits an explicit filter request while the mobile tree is pending", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() => {
      sessionStorage.setItem("ps-filter-expanded", "[]");
      const original = HTMLImageElement.prototype.decode;
      let release!: () => void;
      const pending = new Promise<void>((resolve) => {
        release = resolve;
      });
      Object.assign(window, { releaseReadinessDecode: release });
      HTMLImageElement.prototype.decode = async function () {
        await original.call(this);
        await pending;
      };
    });
    const nodes = Array.from({ length: 24 }, (_, index) => ({
      ...aCollectionNode({ id: index + 100, name: `Folder ${index}`, path: `folder-${index}` }),
      direct_entry_count: 0,
      subtree_entry_count: 0,
      visible_child_count: 0,
    }));
    const rootsGate = Promise.withResolvers<void>();
    await page.route("**/api/v1/outliner/collections?**", async (route) => {
      await rootsGate.promise;
      await route.fulfill({
        json: {
          items: nodes,
          next_cursor: null,
          parent_direct_entry_count: 0,
          revealed: null,
        },
      });
    });
    const catalogs: string[] = [];
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (["/api/v1/tags", "/api/v1/printers", "/api/v1/models/facets"].includes(url.pathname))
        catalogs.push(
          url.pathname === "/api/v1/models/facets" && url.searchParams.has("direct")
            ? `${url.pathname}?direct=true`
            : url.pathname,
        );
    });
    try {
      await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
      await page
        .locator("header")
        .getByRole("button", { name: "Toggle sidebar", exact: true })
        .click();
      const drawer = page.getByRole("dialog", { name: "Library", exact: true });
      await expect(drawer.getByRole("heading", { name: "Library", exact: true })).toBeVisible();
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      expect(catalogs).toEqual([]);
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Filters", exact: true }).click();
      await expect(page.getByRole("dialog", { name: "Filter Models", exact: true })).toBeVisible();
      await expect
        .poll(() => [...catalogs].sort())
        .toEqual([
          "/api/v1/models/facets",
          "/api/v1/models/facets?direct=true",
          "/api/v1/printers",
          "/api/v1/tags",
        ]);
      expect(await phases(page, "complete")).toEqual([]);
    } finally {
      rootsGate.resolve();
      await page.evaluate(() => window.releaseReadinessDecode());
    }
  });

  test("waits for visible image decoding", async ({ page }) => {
    await page.addInitScript(() => {
      const original = HTMLImageElement.prototype.decode;
      let release!: () => void;
      const pending = new Promise<void>((resolve) => {
        release = resolve;
      });
      Object.assign(window, { releaseReadinessDecode: release });
      HTMLImageElement.prototype.decode = async function () {
        await original.call(this);
        await pending;
      };
    });
    await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
    await expect(page.locator("main [data-library-thumbnail] img").first()).toBeVisible();
    await expect.poll(() => phases(page, "tree")).toHaveLength(1);
    expect(await phases(page, "complete")).toEqual([]);
    await page.evaluate(() => window.releaseReadinessDecode());
    await expect.poll(() => phases(page, "complete")).toHaveLength(1);
    await expect(page.locator("main [data-library-thumbnail]").first()).toHaveAttribute(
      "data-library-thumbnail",
      "ready",
    );
  });

  test("does not complete after restoration fails", async ({ page }) => {
    await page.addInitScript(() =>
      sessionStorage.setItem("ps-filter-expanded", JSON.stringify(["maraio"])),
    );
    await page.route("**/api/v1/outliner/restore", (route) =>
      route.fulfill({ status: 503, json: { detail: "temporarily_unavailable" } }),
    );
    await page.goto("/?c=maraio");
    await expect.poll(() => phases(page, "failed")).toHaveLength(1);
    expect(await phases(page, "complete")).toEqual([]);
    await expect(page.getByRole("button", { name: "Retry", exact: true }).first()).toBeVisible();
  });

  test("does not complete after an expected thumbnail fails", async ({ page }) => {
    await page.route("**/api/v1/files/1/thumbnail", (route) =>
      route.fulfill({ status: 503, body: "unavailable" }),
    );
    await page.goto("/?c=maraio");
    await expect(page.locator('main [data-library-thumbnail="failed"]')).toBeVisible();
    await expect.poll(() => phases(page, "failed")).toHaveLength(1);
    expect(await phases(page, "complete")).toEqual([]);
  });

  test("admits only visible thumbnails while critical downloads are pending", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const models = Array.from({ length: 24 }, (_, index) =>
      aModelListItem({
        id: index + 100,
        name: `Viewport ${index}`,
        thumbnail_url: `/api/v1/files/${index + 100}/thumbnail`,
      }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: models.map((model) => ({ kind: "model", model })),
          total: models.length,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    const gate = Promise.withResolvers<void>();
    const requests: number[] = [];
    await page.route("**/api/v1/files/*/thumbnail", async (route) => {
      requests.push(Number(new URL(route.request().url()).pathname.split("/")[4]));
      await gate.promise;
      await route.abort();
    });
    try {
      await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
      await expect.poll(() => requests.length).toBe(6);
      const visible = await page.locator("main .library-model-card").evaluateAll((cards) =>
        cards
          .filter((card) => {
            const rect = card.querySelector("[data-library-thumbnail]")?.getBoundingClientRect();
            return rect && rect.top < innerHeight && rect.bottom > 0;
          })
          .map((card) =>
            Number(
              new URL(
                card.querySelector<HTMLAnchorElement>('a[href^="/models/"]')!.href,
              ).pathname.split("/")[2],
            ),
          ),
      );
      expect(requests.every((id) => visible.includes(id))).toBe(true);
      expect(await phases(page, "complete")).toEqual([]);
      expect(requests).not.toContain(123);
    } finally {
      gate.resolve();
    }
  });

  test("restores the mobile tree before opening without declaring a hidden tree complete", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(() =>
      sessionStorage.setItem("ps-filter-expanded", JSON.stringify(["maraio"])),
    );
    await page.addInitScript(() => {
      window.completedDrawer = null;
      new PerformanceObserver((list) => {
        if (
          !list
            .getEntries()
            .some((entry) => /^printstash:navigation:\d+:complete$/.test(entry.name))
        )
          return;
        const drawer = document.querySelector('[role="dialog"][aria-label="Library"]');
        if (drawer)
          window.completedDrawer = {
            left: drawer.getBoundingClientRect().left,
            running: drawer.getAnimations().filter((animation) => animation.playState === "running")
              .length,
          };
      }).observe({ type: "mark" });
    });
    const restored = page.waitForResponse("**/api/v1/outliner/restore");
    await page.goto("/?c=maraio", { waitUntil: "domcontentloaded" });
    await restored;
    await expect.poll(() => phases(page, "media")).toHaveLength(1);
    expect(await phases(page, "complete")).toEqual([]);
    await page
      .locator("header")
      .getByRole("button", { name: "Toggle sidebar", exact: true })
      .click();
    await expect(
      page
        .getByRole("dialog", { name: "Library", exact: true })
        .getByRole("treeitem", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
    await expect.poll(() => phases(page, "complete")).toHaveLength(1);
    expect(await page.evaluate(() => window.completedDrawer)).toEqual({ left: 0, running: 0 });
  });

  for (const width of [1440, 390]) {
    test(`keeps a deeply nested collection selectable at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const nodes = Array.from({ length: 8 }, (_, index) => ({
        ...aCollectionNode({
          id: index + 1,
          name: `Nested ${index + 1}`,
          path: Array.from({ length: index + 1 }, (_, part) => `nested-${part + 1}`).join("/"),
          parent_id: index || null,
        }),
        direct_entry_count: index === 7 ? 1 : 0,
        subtree_entry_count: 0,
        visible_child_count: index < 7 ? 1 : 0,
      }));
      await page.addInitScript(
        (paths) => sessionStorage.setItem("ps-filter-expanded", JSON.stringify(paths)),
        nodes.map((node) => node.path),
      );
      await page.route("**/api/v1/outliner/restore", (route) =>
        route.fulfill({
          json: {
            collections: [null, ...nodes.map((node) => node.id)].map((parent_id) => ({
              parent_id,
              page: {
                items: nodes.filter((node) => node.parent_id === parent_id),
                next_cursor: null,
                parent_direct_entry_count: 0,
                revealed: null,
              },
            })),
            entries: [
              {
                collection_id: 8,
                page: {
                  items: [
                    {
                      ...aOutlinerModel({
                        id: 88,
                        name: "Nested Model",
                        collection_id: 8,
                        collection: nodes[7].path,
                      }),
                      kind: "model",
                    },
                  ],
                  next_cursor: null,
                },
              },
            ],
          },
        }),
      );
      await page.route("**/api/v1/collections/lookup?**", (route) => {
        const params = new URL(route.request().url()).searchParams;
        const collection = nodes.find((node) =>
          params.has("id")
            ? node.id === Number(params.get("id"))
            : node.path === params.get("path"),
        )!;
        return route.fulfill({
          json: {
            collection,
            ancestors: nodes.filter((node) => collection.path.startsWith(node.path + "/")),
          },
        });
      });
      // The selected branch always restores its ancestors; unrelated remembered
      // branches are deliberately bounded to six by the startup contract.
      await page.goto(`/?c=${encodeURIComponent(nodes[7].path)}`);
      if (width === 390)
        await page
          .locator("header")
          .getByRole("button", { name: "Toggle sidebar", exact: true })
          .click();
      const tree = page.locator(width === 390 ? '[role="dialog"]' : "aside");
      if (width === 390) await expect.poll(async () => (await tree.boundingBox())?.x).toBe(0);
      const positions: number[] = [];
      for (const node of nodes) {
        const row = tree.getByRole("treeitem", { name: node.name, exact: true });
        await expect(row).toBeVisible();
        positions.push((await row.boundingBox())!.x);
      }
      for (let index = 1; index < positions.length; index++) {
        // Every level must remain visibly nested, including levels beyond two.
        expect(positions[index] - positions[index - 1]).toBeGreaterThanOrEqual(8);
      }
      const branch = tree.locator(`[data-tree-node="${nodes[7].path}"]`);
      const leaf = branch.getByRole("treeitem", { name: "Nested Model", exact: true });
      await expect(leaf).toBeVisible();
      await expect(leaf).toHaveAttribute("aria-level", "9");
      expect((await leaf.boundingBox())!.width).toBeGreaterThan(40);
      const target = page
        .locator(width === 390 ? '[role="dialog"]' : "aside")
        .getByRole("treeitem", { name: "Nested 8", exact: true });
      await target.scrollIntoViewIfNeeded();
      expect((await target.boundingBox())!.width).toBeGreaterThan(40);
      await target.click();
      await expect(page).toHaveURL(new RegExp("c=" + encodeURIComponent(nodes[7].path)));
    });
  }

  test.describe("mixed folder view observer", () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.route("**/", (route) =>
        route.fulfill({
          contentType: "text/html",
          body: '<aside class="bg-sidebar" style="width:200px;height:100px">Tree</aside><main><h1>Library</h1><input data-model-search><div data-collection-path="folder">Folder</div></main>',
        }),
      );
    });

    test("rejects missing Models in a mixed folder view", async ({ page }) => {
      await page.addInitScript(installObserver, {
        user: { id: 1 },
        locale: "en",
        target: {
          expanded: [],
          collection: null,
          titles: { en: "Library", es: "Biblioteca" },
          branches: [],
          leaves: [],
          folders: ["folder"],
          entries: [{ path: "/models/1", media: "missing" }],
        },
      });
      await page.goto("/");
      await page.evaluate(
        () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      );
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeNull();
      const published = await page.evaluate(() => {
        document
          .querySelector("main")!
          .insertAdjacentHTML(
            "beforeend",
            '<article data-library-entry="/models/1"><div data-library-thumbnail="missing">No image</div></article>',
          );
        return performance.now();
      });
      await page.waitForFunction(() => window.libraryObservation.complete !== null);
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeGreaterThan(
        published,
      );
    });

    test("waits for decoded media in a mixed folder view", async ({ page }) => {
      await page.addInitScript(installObserver, {
        user: { id: 1 },
        locale: "en",
        target: {
          expanded: [],
          collection: null,
          titles: { en: "Library", es: "Biblioteca" },
          branches: [],
          leaves: [],
          folders: ["folder"],
          entries: [{ path: "/models/1", media: "available" }],
        },
      });
      const imageGate = Promise.withResolvers<void>();
      await page.route("**/pending-image.svg", async (route) => {
        await imageGate.promise;
        await route.fulfill({
          contentType: "image/svg+xml",
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"><rect width="80" height="80" fill="red"/></svg>',
        });
      });
      await page.route("**/", (route) =>
        route.fulfill({
          contentType: "text/html",
          body: '<aside class="bg-sidebar" style="width:200px;height:100px">Tree</aside><main><h1>Library</h1><input data-model-search><div data-collection-path="folder">Folder</div><article data-library-entry="/models/1"><div data-library-thumbnail="pending"><img width="80" height="80" src="/pending-image.svg"></div></article></main>',
        }),
      );
      try {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.evaluate(
          () =>
            new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
        );
        expect(await page.evaluate(() => window.libraryObservation.complete)).toBeNull();
        const released = await page.evaluate(() => performance.now());
        imageGate.resolve();
        await page.waitForFunction(() => window.libraryObservation.complete !== null);
        expect(await page.evaluate(() => window.libraryObservation.complete)).toBeGreaterThan(
          released,
        );
        await expect(page.locator("img")).toHaveJSProperty("naturalWidth", 80);
      } finally {
        imageGate.resolve();
      }
    });
  });

  for (const kind of ["branch", "leaf"] as const) {
    test(`rejects a same-named ${kind} with the wrong identity`, async ({ page }) => {
      const attribute = kind === "branch" ? "data-outliner-collection" : "data-outliner-entry";
      const destination = kind === "branch" ? "expected" : "/models/1";
      await page.route("**/", (route) =>
        route.fulfill({
          contentType: "text/html",
          body: `<aside class="bg-sidebar" style="width:200px;height:100px"><button role="button" title="Repeated" ${attribute}="wrong" style="width:100px">Repeated</button></aside><main><h1>Library</h1><input data-model-search></main>`,
        }),
      );
      await page.addInitScript(installObserver, {
        user: { id: 1 },
        locale: "en",
        target: {
          expanded: [],
          collection: null,
          titles: { en: "Library", es: "Biblioteca" },
          branches: kind === "branch" ? ["Repeated"] : [],
          leaves: kind === "leaf" ? ["Repeated"] : [],
          entries: [],
          branchPaths: kind === "branch" ? [destination] : [],
          leafPaths: kind === "leaf" ? [destination] : [],
        },
      });
      await page.goto("/");
      await page.evaluate(
        () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      );
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeNull();
      const corrected = await page.locator("aside button").evaluate(
        (button, { attribute, destination }) => {
          button.setAttribute(attribute, destination);
          return performance.now();
        },
        { attribute, destination },
      );
      await page.waitForFunction(() => window.libraryObservation.complete !== null);
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeGreaterThan(
        corrected,
      );
    });
  }

  test("exposes restored row identities", async ({ page }) => {
    const node = aCollectionNode({ id: 1, name: "Parts", path: "parts" });
    const model = aOutlinerModel({ id: 11, name: "Repeated" });
    const multipart = aOutlinerModel({ id: 12, name: "Repeated" });
    await page.addInitScript(() => sessionStorage.setItem("ps-filter-expanded", '["parts"]'));
    await page.route("**/api/v1/outliner/restore", (route) =>
      route.fulfill({
        json: {
          collections: [
            {
              parent_id: null,
              page: {
                items: [
                  {
                    ...node,
                    direct_entry_count: 2,
                    subtree_entry_count: 2,
                    visible_child_count: 0,
                  },
                ],
                next_cursor: null,
                parent_direct_entry_count: 0,
                revealed: null,
              },
            },
            {
              parent_id: 1,
              page: { items: [], next_cursor: null, parent_direct_entry_count: 2, revealed: null },
            },
          ],
          entries: [
            {
              collection_id: 1,
              page: {
                items: [
                  { ...model, kind: "model" },
                  { ...multipart, kind: "multipart" },
                ],
                next_cursor: null,
              },
            },
          ],
        },
      }),
    );
    await page.goto("/");
    const tree = page.locator("aside");
    await expect(tree.getByRole("treeitem", { name: "Parts", exact: true })).toHaveAttribute(
      "data-outliner-collection",
      "parts",
    );
    const repeated = tree.getByRole("treeitem", { name: "Repeated", exact: true });
    await expect
      .poll(() =>
        repeated.evaluateAll((rows) =>
          rows.map((row) => row.getAttribute("data-outliner-entry")).sort(),
        ),
      )
      .toEqual(["/models/11", "/multipart-models/12"]);
  });

  test("keeps the measurement clock across a document restart", async ({ page }) => {
    let documents = 0;
    await page.route("**/", (route) => {
      documents++;
      return route.fulfill({
        contentType: "text/html",
        body:
          documents === 1
            ? "<main><h1>Starting</h1></main><script>setTimeout(() => location.reload(), 80)</script>"
            : '<aside class="bg-sidebar" style="width:200px;height:100px">Tree</aside><main><h1>Library</h1><input data-model-search></main>',
      });
    });
    await page.addInitScript(installObserver, {
      user: { id: 1 },
      locale: "en",
      target: {
        expanded: [],
        collection: null,
        titles: { en: "Library", es: "Biblioteca" },
        branches: [],
        leaves: [],
        entries: [],
        folders: [],
      },
    });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.libraryObservation?.complete !== null);
    const observed = await page.evaluate(() => window.libraryObservation);
    expect(documents).toBe(2);
    expect(observed.started).toBeLessThan(0);
    expect(observed.complete).toBeGreaterThanOrEqual(80);
    expect(observed.errors).toEqual([]);
  });

  for (const event of ["click", "input"] as const) {
    test(`starts interaction timing at the actual ${event}`, async ({ page }) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.route("**/", (route) =>
        route.fulfill({
          contentType: "text/html",
          body: '<aside class="bg-sidebar" style="width:200px;height:100px">Tree</aside><main><h1>Library</h1><input data-model-search><button>Next</button></main>',
        }),
      );
      const target = {
        expanded: [],
        collection: null,
        titles: { en: "Library", es: "Biblioteca" },
        branches: [],
        leaves: [],
        entries: [],
        folders: [],
      };
      await page.addInitScript(installObserver, { user: { id: 1 }, locale: "en", target });
      await page.goto("/");
      await page.waitForFunction(() => window.libraryObservation.complete !== null);
      const previous = await page.evaluate(() => window.libraryObservation.started);
      const control =
        event === "click" ? page.getByRole("button", { name: "Next" }) : page.locator("input");
      await control.evaluate(observeInteraction, { event, target });
      await page.evaluate(
        () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      );
      expect(await page.evaluate(() => window.libraryObservation.started)).toBe(previous);
      const armed = await page.evaluate(() => performance.now());
      if (event === "click") await control.click();
      else await control.fill("query");
      expect(await page.evaluate(() => window.libraryObservation.started)).toBeGreaterThan(armed);
    });
  }

  for (const device of ["desktop", "mobile"]) {
    test(`the independent observer waits for usable ${device} library controls`, async ({
      page,
    }) => {
      await page.setViewportSize(
        device === "mobile" ? { width: 390, height: 844 } : { width: 1440, height: 900 },
      );
      await page.route("**/", (route) =>
        route.fulfill({
          contentType: "text/html",
          body: '<aside class="bg-sidebar" style="width:200px;height:100px">Tree</aside><main><h1>Library</h1><input data-model-search hidden disabled><input data-model-search disabled><button aria-label="Filters" hidden>Filters</button><button disabled>Filters</button></main>',
        }),
      );
      await page.addInitScript(installObserver, {
        user: { id: 1 },
        locale: "en",
        target: {
          expanded: [],
          collection: null,
          titles: { en: "Library", es: "Biblioteca" },
          branches: [],
          leaves: [],
          entries: [],
          folders: [],
        },
      });
      await page.goto("/");
      await page.evaluate(
        () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      );
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeNull();
      const enabled = await page.evaluate(() => {
        document.querySelector<HTMLInputElement>("[data-model-search]:not([hidden])")!.disabled =
          false;
        return performance.now();
      });
      if (device === "mobile") {
        await page.evaluate(
          () =>
            new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
        );
        expect(await page.evaluate(() => window.libraryObservation.complete)).toBeNull();
        await page.locator("button:not([hidden])").evaluate((button: HTMLButtonElement) => {
          button.disabled = false;
        });
      }
      await page.waitForFunction(() => window.libraryObservation.complete !== null);
      expect(await page.evaluate(() => window.libraryObservation.complete)).toBeGreaterThan(
        enabled,
      );
    });
  }
});
