/** Loaded pages keep their cursor order while measured rows bound the mounted cards. */
import { expect, test, type Page } from "@playwright/test";
import {
  aModel,
  aModelListItem,
  aMultipartModel,
  aCollectionNode,
} from "../../src/test-support/factories";
import { useMockApi, collectPageProblems } from "./_setup";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";
import { settledTop } from "./_library";
import { scrollToLibraryEntry } from "./_scroll";

useMockApi();

function delayFirstScrollNotices(page: Page): Promise<void> {
  return page.evaluate(() => {
    const { scrollTo } = Element.prototype;
    const scroll: (this: Element, options: ScrollToOptions) => void = scrollTo;
    const hold = (event: Event) => event.stopImmediatePropagation();
    const release = () => {
      Element.prototype.scrollTo = scrollTo;
      window.removeEventListener("scroll", hold, true);
    };
    Element.prototype.scrollTo = function (this: Element, options?: ScrollToOptions | number) {
      if (!(options instanceof Object)) return;
      scroll.call(this, options);
      if ((options.top ?? 0) > 0) release();
    };
    window.addEventListener("scroll", hold, true);
    setTimeout(release, 1_500);
  });
}

// These specs supply synthetic list pages. Supply their matching detail reads
// too, since visible cards now display revision/geometry evidence from them.
test.beforeEach(async ({ page }) => {
  await page.route(/\/api\/v1\/models\/\d+$/, (route) => {
    const id = Number(new URL(route.request().url()).pathname.split("/").at(-1));
    return id >= 100 ? route.fulfill({ json: aModel({ id }) }) : route.fallback();
  });
});

async function scrollLibrary(page: Page, offset: "start" | "end") {
  await page.locator("main").evaluate((main, end) => {
    const scroll = main;
    scroll.scrollTop = end === "end" ? scroll.scrollHeight : 0;
  }, offset);
}

async function openFocusGallery(page: Page) {
  await page.route("**/api/v1/collections/children?**", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await page.route("**/api/v1/models/browse?**", (route) =>
    route.fulfill({
      json: {
        items: Array.from({ length: 192 }, (_, index) => ({
          kind: "model",
          model: aModelListItem({ id: 100 + index, name: `Focus Model ${index + 1}` }),
        })),
        total: 192,
        next_cursor: null,
        browse_revision: "r1",
        authorization_revision: "a1",
        geometry_revision: null,
      },
    }),
  );
  await page.goto("/?type=all");
}

test.describe("Phone gallery focus", () => {
  test.use({ ...PIXEL_9, viewport: PIXEL_9_LANDSCAPE });

  test("keeps a focused second-column card visible when rotating the phone", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await openFocusGallery(page);
    const library = page
      .getByRole("navigation", { name: "Navigation" })
      .getByRole("link", { name: "Library", exact: true });
    if ((await library.getAttribute("aria-expanded")) === "true") await library.click();
    const card = page.getByRole("link", { name: "Focus Model 40", exact: true });
    await scrollToLibraryEntry(page, card);
    const columnStart = () => card.evaluate((node) => node.getBoundingClientRect().left);
    await expect.poll(columnStart).toBeGreaterThan(PIXEL_9_LANDSCAPE.width / 2);
    await card.focus();
    await card.evaluate((node) => {
      const main = node.closest("main")!;
      main.scrollTop +=
        node.getBoundingClientRect().top - main.getBoundingClientRect().top - main.clientHeight / 2;
    });
    await settledTop(card);
    await expect(card).toBeFocused();
    await expect(card).toBeInViewport();
    await page.setViewportSize(PIXEL_9.viewport);
    await expect.poll(columnStart).toBeLessThan(PIXEL_9.viewport.width / 2);
    await settledTop(card);
    await expect(card).toBeInViewport({ ratio: 1 });
    await expect(card).toBeFocused();
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await expect.poll(columnStart).toBeGreaterThan(PIXEL_9_LANDSCAPE.width / 2);
    await settledTop(card);
    await expect(card).toBeInViewport();
    await expect(card).toBeFocused();
  });

  test("does not scroll back to an offscreen focus target on rotation", async ({ page }) => {
    await openFocusGallery(page);
    const first = page.getByRole("link", { name: "Focus Model 1", exact: true });
    await first.focus();
    await scrollLibrary(page, "end");
    const last = page.getByRole("link", { name: "Focus Model 192", exact: true });
    await expect(last).toBeVisible();
    await settledTop(last);
    await expect(first).not.toBeInViewport();
    await page.setViewportSize(PIXEL_9.viewport);
    await settledTop(first);
    await expect(first).toBeFocused();
    await expect(first).not.toBeInViewport();
    const main = page.getByRole("main");
    await expect
      .poll(() => main.evaluate((node) => node.scrollTop / (node.scrollHeight - node.clientHeight)))
      .toBeGreaterThan(0.9);
  });
});

test.describe("Loaded Library surfaces", () => {
  test("bounds loaded cards while retaining the final Model", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    const cursors: (string | null)[] = [];
    const pages: { start: number; count: number }[] = [];
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) => {
      const params = new URL(route.request().url()).searchParams;
      const limit = Number(params.get("limit"));
      expect(limit).toBeGreaterThan(0);
      expect(limit).toBeLessThanOrEqual(100);
      const cursor = params.get("cursor");
      cursors.push(cursor);
      const start = cursor === null ? 0 : Number(cursor);
      const count = Math.min(limit, 192 - start);
      pages.push({ start, count });
      return route.fulfill({
        json: {
          items: Array.from({ length: count }, (_, index) => ({
            kind: "model",
            model: aModelListItem({
              id: start + index + 100,
              name: `Loaded Model ${start + index + 1}`,
              tags: index % 3 === 0 ? ["A long tag that wraps to exercise measured card rows"] : [],
            }),
          })),
          total: 192,
          next_cursor: start + count < 192 ? String(start + count) : null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      });
    });
    await page.goto("/?type=all");
    await expect(
      page
        .getByRole("main")
        .getByRole("link", { name: /Loaded Model 1\b/ })
        .first(),
    ).toBeVisible();
    await expect
      .poll(
        async () => {
          await scrollLibrary(page, "end");
          return pages.some((page) => page.start + page.count === 192);
        },
        { timeout: 20_000 },
      )
      .toBe(true);
    await scrollLibrary(page, "end");
    await expect(page.getByRole("link", { name: /Loaded Model 192\b/ })).toBeVisible();
    expect(cursors[0]).toBeNull();
    for (let index = 1; index < pages.length; index += 1) {
      expect(pages[index].start).toBe(pages[index - 1].start + pages[index - 1].count);
    }
    expect(await page.locator("main [data-library-key]").count()).toBeLessThan(60);
    await page.screenshot({ path: test.info().outputPath("virtual-gallery-end.png") });
    expect(problems).toEqual([]);
  });

  test("retains a focused card while its row leaves the viewport", async ({ page }) => {
    await openFocusGallery(page);
    const anchor = page.getByRole("link", { name: /Focus Model 3\b/ }).first();
    await anchor.focus();
    await scrollLibrary(page, "end");
    await expect(anchor).toBeFocused();
    await expect(page.getByRole("link", { name: /Focus Model 192\b/ })).toBeVisible();
    await anchor.press("Tab");
    await expect
      .poll(() =>
        page.evaluate(() =>
          document.activeElement?.closest("[data-library-key]")?.getAttribute("data-library-key"),
        ),
      )
      .not.toBeNull();
  });

  test("never paints an empty gallery while the columns change", async ({ page }) => {
    await openFocusGallery(page);
    await scrollLibrary(page, "end");
    const last = page.getByRole("link", { name: "Focus Model 192", exact: true });
    await expect(last).toBeVisible();
    await page.evaluate(() => {
      const frame = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = (callback) => frame(() => frame(callback));
    });

    for (let turn = 0; turn < 8; turn++) {
      await page.setViewportSize({ width: 1920, height: 1080 });
      const cards = page.locator("[data-library-key]");
      await expect
        .poll(() => cards.first().evaluate((card) => card.getBoundingClientRect().width))
        .toBeLessThan(330);
      await settledTop(cards.first());
      const painted = page.locator("main").evaluate(async (main) => {
        const showsCards = () => {
          const viewport = main.getBoundingClientRect();
          return Array.from(main.querySelectorAll("[data-library-key]")).some((card) => {
            const bounds = card.getBoundingClientRect();
            return bounds.bottom > viewport.top && bounds.top < viewport.bottom;
          });
        };
        const probe = document.body.appendChild(document.createElement("div"));
        probe.style.cssText = "position:fixed;visibility:hidden;width:1px";
        const frames: boolean[] = [];
        await new Promise<void>((resolve) => {
          const beforePaint = new ResizeObserver(() => {
            if (innerWidth === 390) frames.push(showsCards());
            if (frames.length === 20) resolve();
            else
              requestAnimationFrame(() => {
                probe.style.height = `${(probe.offsetHeight + 1) % 2}px`;
              });
          });
          beforePaint.observe(probe);
        });
        probe.remove();
        return frames;
      });
      await page.setViewportSize({ width: 390, height: 844 });
      expect(await painted).not.toContain(false);
    }
  });

  test("measures mixed cards after changing the grid columns", async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: Array.from({ length: 144 }, (_, index) =>
            index % 3 === 0
              ? {
                  kind: "multipart",
                  multipart: aMultipartModel({
                    id: 100 + index,
                    name: `Multipart ${index}`,
                    tags: ["Tall content", "Extra tag"],
                  }),
                }
              : {
                  kind: "model",
                  model: aModelListItem({
                    id: 100 + index,
                    name: `Model ${index} ${"longname ".repeat(index % 5)}`,
                  }),
                },
          ),
          total: 144,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.goto("/?type=all");
    await expect(page.locator('[data-library-renderer="virtual"]').first()).toBeVisible();
    await scrollLibrary(page, "end");
    const last = page.getByRole("link", { name: /^Model 143 / });
    await expect(last).toBeVisible();
    // Pick the reading card only once the end rows are measured, or the grid
    // restores a card the test did not choose.
    await settledTop(last);
    const anchor = await page.locator("main").evaluate((main) => {
      const { top, bottom } = main.getBoundingClientRect();
      const node = Array.from(main.querySelectorAll<HTMLElement>("[data-library-key]")).find(
        (candidate) => {
          const bounds = candidate.getBoundingClientRect();
          return bounds.bottom > top && bounds.top < bottom;
        },
      );
      if (!node?.dataset.libraryKey) throw new Error("Missing visible reading anchor");
      return node.dataset.libraryKey;
    });
    await page.setViewportSize({ width: 390, height: 844 });
    // Virtual rows are measured on successive animation frames after resizing.
    await expect
      .poll(() =>
        page.getByRole("main").evaluate((main, key) => {
          const viewport = main.getBoundingClientRect();
          const card = main
            .querySelector(`[data-library-key="${CSS.escape(key)}"]`)
            ?.getBoundingClientRect();
          const rows = Array.from(
            main.querySelectorAll(".library-virtual-row > [data-index]"),
            (row) => row.getBoundingClientRect(),
          );
          return {
            anchorVisible: !!card && card.bottom > viewport.top && card.top < viewport.bottom,
            fitsWidth: main.scrollWidth <= main.clientWidth,
            measuredRows: rows.length > 1 && rows.every((row) => row.height > 0),
            rowsOverlap: rows.some(
              (row, index) => index > 0 && row.top < rows[index - 1]!.bottom - 1,
            ),
          };
        }, anchor),
      )
      .toEqual({ anchorVisible: true, fitsWidth: true, measuredRows: true, rowsOverlap: false });
  });

  test("keeps focus when 60 native entries grow into 80 virtual entries", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) => {
      const cursor = new URL(route.request().url()).searchParams.get("cursor");
      const start = cursor === null ? 0 : Number(cursor);
      return route.fulfill({
        json: {
          items: Array.from({ length: 20 }, (_, index) => ({
            kind: "model",
            model: aModelListItem({
              id: 100 + start + index,
              name: `Threshold Model ${start + index + 1}`,
            }),
          })),
          // A known total over the native limit starts virtual. The switch
          // happens when the Library grows while it is being read.
          total: start < 60 ? 60 : 80,
          next_cursor: start + 20 < 80 ? String(start + 20) : null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      });
    });
    await page.goto("/?type=all");
    const anchor = page.getByRole("link", { name: /Threshold Model 1\b/ }).first();
    await expect(page.locator('[data-library-renderer="native"]')).toBeVisible();
    await anchor.focus();
    for (let pages = 2; pages <= 3; pages += 1) {
      await scrollLibrary(page, "end");
      await expect(
        page.locator(`[data-library-key="/models/${100 + pages * 20 - 1}"]`),
      ).toBeAttached();
    }
    await expect(page.locator('[data-library-renderer="native"]')).toBeVisible();
    await expect(anchor).toBeFocused();
    await scrollLibrary(page, "end");
    await expect(page.locator('[data-library-renderer="virtual"]')).toBeVisible();
    await expect(anchor).toBeFocused();
  });

  test("keeps the Model drag preview visible while scrolling", async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: Array.from({ length: 192 }, (_, index) => ({
            kind: "model",
            model: aModelListItem({
              id: 100 + index,
              name: `Drag Model ${index + 1}`,
              effective_role: "admin",
            }),
          })),
          total: 192,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.goto("/?type=all");
    const source = page.locator('[data-library-key="/models/100"] article');
    const preview = source.locator("[data-model-preview]");
    const dragPreview = page.locator("[data-gallery-drag-preview]");
    await expect(preview).toBeVisible();
    const box = (await preview.boundingBox())!;
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    try {
      await page.mouse.move(x + 16, y, { steps: 4 });
      await expect(dragPreview).toBeVisible();
      await scrollLibrary(page, "end");
      await expect(page.getByRole("link", { name: /Drag Model 192\b/ })).toBeVisible();
      await expect(dragPreview).toBeVisible();
    } finally {
      await page.mouse.up();
    }
    await expect(dragPreview).toHaveCount(0);
  });

  test("selects a loaded range whose first Model is no longer visible", async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: Array.from({ length: 192 }, (_, index) => ({
            kind: "model",
            model: aModelListItem({ id: 100 + index, name: `Range Model ${index + 1}` }),
          })),
          total: 192,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.goto("/?type=all");
    await page
      .getByRole("link", { name: /Range Model 1\b/ })
      .first()
      .hover();
    await page.getByRole("checkbox", { name: "Select Range Model 1", exact: true }).check();
    await page.getByRole("button", { name: "Done", exact: true }).focus();
    await scrollLibrary(page, "end");
    await page.getByRole("link", { name: /Range Model 192\b/ }).click({ modifiers: ["Shift"] });
    await expect(page.getByRole("main").getByText("192 selected", { exact: true })).toBeVisible();
  });

  test("keeps status shortcuts within the mobile work surface", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/models/facets**", (route) =>
      route.fulfill({
        json: {
          file_type: [],
          material_type: [],
          slicer_name: [],
          printer_model: [],
          revision_status: [
            { value: "known_good", count: 3 },
            { value: "needs_test", count: 1 },
          ],
          print_outcome: [],
          storage: [],
          printed: [],
        },
      }),
    );
    await page.goto("/?type=all");
    await expect(page.getByRole("radio", { name: /^Ready/ })).toBeVisible();
    expect(
      await page.getByRole("main").evaluate((main) => main.scrollWidth <= main.clientWidth),
    ).toBe(true);
    const filters = page.getByRole("main").getByRole("button", { name: "Filters", exact: true });
    const visible = await filters.filter({ visible: true }).boundingBox();
    expect(visible?.width).toBeGreaterThanOrEqual(40);
  });

  for (const recovery of ["available", "removed", "stale", "scrolled late"] as const) {
    test(`reconstructs six virtual pages when the anchor is ${recovery}`, async ({ page }) => {
      // Twelve paginated reads plus a real detail-page visit need room on a busy runner.
      test.setTimeout(60_000);
      await page.setViewportSize({ width: 1920, height: 1080 });
      let returning = false;
      let rejectedCursor = false;
      const restored: (string | null)[] = [];
      const requested = new Set<string | null>();
      await page.route("**/api/v1/collections/children?**", (route) =>
        route.fulfill({ json: { items: [], next_cursor: null } }),
      );
      await page.route("**/api/v1/models/1", (route) =>
        route.fulfill({ json: aModel({ id: 1, name: "skadis_kitchen-roll_screw", files: [] }) }),
      );
      await page.route("**/api/v1/models/browse?**", (route) => {
        const cursor = new URL(route.request().url()).searchParams.get("cursor");
        requested.add(cursor);
        if (returning) restored.push(cursor);
        if (returning && cursor === "24" && recovery === "stale") {
          rejectedCursor = true;
          return route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } });
        }
        const start = cursor === null ? 0 : Number(cursor.replace("fresh-", ""));
        // The sixth page adds enough rows to move the sentinel out of the viewport.
        const count = start === 120 ? 72 : 24;
        const end = start + count;
        const models = Array.from({ length: count }, (_, index) => {
          const number = start + index;
          return aModelListItem({
            id: number === 102 ? 1 : number + 100,
            name: number === 102 ? "skadis_kitchen-roll_screw" : `Reconstructed Model ${number}`,
          });
        });
        return route.fulfill({
          json: {
            items: models
              .filter((model) => !(returning && recovery === "removed" && model.id === 1))
              .map((model) => ({ kind: "model", model })),
            total: 216,
            next_cursor: end < 216 ? `${rejectedCursor ? "fresh-" : ""}${end}` : null,
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          },
        });
      });
      await page.goto("/?type=all");
      await expect(
        page.getByRole("link", { name: "Reconstructed Model 0", exact: true }),
      ).toBeVisible();
      for (let pages = 2; pages <= 6; pages += 1) {
        // Read down to the last loaded card, as a reader does. Jumping to the
        // grid's end could land past a page anticipation already fetched and
        // reach for page seven.
        const last = page.locator(`[data-library-key="/models/${100 + (pages - 1) * 24 - 1}"]`);
        await scrollToLibraryEntry(page, last);
        await expect(
          page.locator(`[data-library-key="/models/${100 + (pages - 1) * 24}"]`),
        ).toBeAttached();
      }
      expect(requested).not.toContain("192");
      const anchor = page
        .getByRole("main")
        .getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
      // Keep the selected row away from the next-page sentinel: reconstruction
      // must restore visited pages without a new user scroll requesting page seven.
      await scrollToLibraryEntry(page, anchor);
      await anchor.click();
      const openPage = page
        .locator("#model-drawer")
        .getByRole("link", { name: "Open page", exact: true });
      await expect(openPage).toBeVisible();
      await scrollToLibraryEntry(page, anchor);
      const before = await settledTop(anchor);
      // Install before leaving so the query eviction timer uses this clock.
      await page.clock.install();
      const trips = recovery === "scrolled late" ? 6 : 1;
      for (let trip = 0; trip < trips; trip += 1) {
        returning = false;
        restored.length = 0;
        await openPage.click();
        await expect(
          page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
        ).toBeVisible();
        await page.clock.runFor(1_000);
        await page.clock.fastForward(301_000);
        if (recovery === "scrolled late") await delayFirstScrollNotices(page);
        returning = true;
        await page.getByRole("link", { name: "Back", exact: true }).click();
        if (recovery !== "removed") {
          await expect(anchor).toBeVisible();
          const top = () => anchor.evaluate((node) => node.getBoundingClientRect().top);
          await expect.poll(top).toBeCloseTo(before, 0);
          expect(await settledTop(anchor)).toBeCloseTo(before, 0);
        } else {
          await expect(
            page.getByText(
              "Your previous reading position could not be restored. Showing the start of this view.",
            ),
          ).toBeVisible();
        }
        expect(restored.filter((cursor) => cursor !== null)).toEqual(
          recovery === "stale"
            ? ["24", "fresh-24", "fresh-48", "fresh-72", "fresh-96", "fresh-120"]
            : ["24", "48", "72", "96", "120"],
        );
        expect(restored).not.toContain("192");
      }
    });
  }

  test("bounds loaded Collection cards", async ({ page }) => {
    const collections = Array.from({ length: 192 }, (_, index) =>
      aCollectionNode({
        id: 100 + index,
        name: `Collection ${index}`,
        path: `collection-${index}`,
        display_path: `Collection ${index}`,
      }),
    );
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: collections, next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: [],
          total: 0,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.goto("/?type=all");
    const main = page.getByRole("main");
    await expect(main.getByRole("button", { name: /Collection 0\b/ })).toBeVisible();
    await main.getByRole("button", { name: /^\d+ more$/ }).click();
    // A window of rows about a screen each way, never every loaded card.
    expect(await main.locator("[data-collection-path]").count()).toBeLessThan(collections.length);
    await scrollLibrary(page, "end");
    await expect(main.getByRole("button", { name: /Collection 191\b/ })).toBeInViewport();
    await expect(main.getByRole("button", { name: /Collection 0\b/ })).toHaveCount(0);
    expect(await main.locator("[data-collection-path]").count()).toBeLessThan(collections.length);
  });

  test("keeps a multipart tag draft when columns change", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    let multipart = aMultipartModel({ id: 90, name: "Persistent multipart", tags: ["Existing"] });
    const writes: { body: string | null; base: string | undefined }[] = [];
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: Array.from({ length: 144 }, (_, index) =>
            index === 1
              ? { kind: "multipart", multipart }
              : {
                  kind: "model",
                  model: aModelListItem({ id: 100 + index, name: `Dialog Model ${index}` }),
                },
          ),
          total: 144,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.route("**/api/v1/multipart-models/90/tags", (route) => {
      writes.push({
        body: route.request().postData(),
        base: route.request().headers()["if-match"],
      });
      multipart = { ...multipart, tags: ["Existing", "Resize draft"], edit_version: 2 };
      return route.fulfill({ json: multipart });
    });
    await page.goto("/?type=all");
    await page
      .getByRole("button", { name: "Edit tags for Persistent multipart", exact: true })
      .click();
    const dialog = page.getByRole("dialog", {
      name: "Edit tags — Persistent multipart",
      exact: true,
    });
    await dialog.getByLabel("Find or create tag", { exact: true }).fill("Resize draft");
    await dialog.getByLabel("Find or create tag", { exact: true }).press("Enter");
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Resize draft", exact: true })).toBeVisible();
    await dialog.getByRole("button", { name: "Save tags", exact: true }).click();
    await expect(dialog).toBeHidden();
    expect(writes).toEqual([
      {
        body: JSON.stringify({ tags: ["Existing", "Resize draft"] }),
        base: `"multipart-90-e${multipart.edit_epoch}-v1"`,
      },
    ]);
  });
});
