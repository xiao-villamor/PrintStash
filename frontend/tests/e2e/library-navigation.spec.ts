/** Library detail return belongs to the exact displayed history entry. */
import { expect, test, type WebSocketRoute } from "@playwright/test";
import { useMockApi } from "./_setup";
import { scrollToEnd, scrollToLibraryEntry } from "./_scroll";
import { settleLibraryRead, settledTop } from "./_library";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { aModel, aModelListItem, aMultipartModel } from "../../src/test-support/factories";

useMockApi();

// These specs supply synthetic list pages. Supply their matching detail reads
// too, since visible cards now display revision/geometry evidence from them.
test.beforeEach(async ({ page }) => {
  await page.route(/\/api\/v1\/models\/\d+$/, (route) => {
    const id = Number(new URL(route.request().url()).pathname.split("/").at(-1));
    return id >= 100 ? route.fulfill({ json: aModel({ id }) }) : route.fallback();
  });
});

test.describe("Library navigation", () => {
  test("consumes a filtered New collection link once across browser history", async ({ page }) => {
    await page.goto("/?type=all&sort=date-desc");
    await collapseNavigationSidebar(page);
    const origin = page.url();

    await page.goto("/?c=maraio&file_type=gcode&newCollection=1&sort=name-asc");
    const dialog = page.getByRole("dialog", { name: "New collection" });
    await expect(dialog.getByRole("textbox", { name: "Name" })).toBeFocused();
    await expect(page).toHaveURL(
      (url) => url.searchParams.has("cid") && !url.searchParams.has("newCollection"),
    );
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await collapseNavigationSidebar(page);
    const filtered = page.url();
    expect(new URL(filtered).searchParams.get("file_type")).toBe("gcode");
    await page.goBack();
    await expect(page).toHaveURL(origin);
    await page.goForward();
    await expect(page).toHaveURL(filtered);
    await page.reload();
    await expect(page.getByText("File type: G-code", { exact: true })).toBeVisible();
    await expect(page).toHaveURL(filtered);
    await expect(dialog).toHaveCount(0);
  });

  test("recovers when an import invalidates an automatic library refresh", async ({ page }) => {
    let importing = false;
    let rejected = 0;
    const subscription = Promise.withResolvers<WebSocketRoute>();
    await page.routeWebSocket(/\/api\/v1\/events\/ws\?/, subscription.resolve);
    await page.route("**/api/v1/models/browse/revision", (route) => {
      return route.fulfill({
        json: {
          browse_revision: importing ? "r2" : "r1",
          authorization_revision: "a1",
          geometry_revision: "g1",
        },
      });
    });
    await page.route("**/api/v1/models/browse?**", (route) => {
      if (importing && rejected < 2) {
        rejected++;
        return route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } });
      }
      return route.fulfill({
        json: {
          items: [
            {
              kind: "model",
              model: aModelListItem({
                id: 101,
                name: importing ? "Newly imported bracket" : "Original bracket",
                thumbnail_url: null,
              }),
            },
          ],
          total: 1,
          next_cursor: null,
          browse_revision: importing ? "r2" : "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      });
    });
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Original bracket", exact: true }),
    ).toBeVisible();
    const socket = await subscription.promise;
    importing = true;
    await expect
      .poll(() => {
        // The first notice may coalesce with the initial probe on a busy runner.
        if (rejected === 0) socket.send(JSON.stringify({ type: "resync" }));
        return rejected;
      })
      .toBeGreaterThan(0);
    await expect.poll(() => rejected).toBe(2);
    await expect(
      page.getByRole("heading", { name: "Newly imported bracket", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("This request could not be completed. Try again.", { exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByText(
        "Your previous reading position could not be restored. Showing the start of this view.",
        { exact: true },
      ),
    ).toHaveCount(0);
  });

  test("recovers an unaccepted Library read automatically", async ({ page }) => {
    const model = aModelListItem({ id: 1, name: "Recovered initial read" });
    let reads = 0;
    let recoverable = false;
    await page.route("**/api/v1/models/browse?**", (route) => {
      reads += 1;
      return !recoverable
        ? route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } })
        : route.fulfill({
            json: {
              items: [{ kind: "model", model }],
              total: 1,
              next_cursor: null,
              browse_revision: "r1",
              authorization_revision: "a1",
              geometry_revision: null,
            },
          });
    });
    await page.goto("/?type=all&sort=date-desc");
    const refresh = page.getByRole("main").getByRole("button", { name: "Refresh library" });
    await expect.poll(() => reads).toBeGreaterThanOrEqual(2);
    await expect(refresh).toBeHidden();
    const beforeRefresh = reads;
    expect(beforeRefresh).toBeGreaterThan(0);
    const link = page
      .getByRole("main")
      .getByRole("link", { name: new RegExp(model.name) })
      .first();
    recoverable = true;

    await settleLibraryRead(page, link);

    await expect(link).toBeVisible();
    await expect(refresh).toBeHidden();
    expect(reads).toBe(beforeRefresh + 1);
  });

  for (const kind of ["Model", "Multipart set"] as const) {
    test(`restores the originating Library history entry for a ${kind}`, async ({ page }) => {
      const model = aModelListItem({ id: 1, name: "skadis_kitchen-roll_screw", starred: true });
      const multipart = aMultipartModel({ id: 90, name: "Navigation set", starred: true });
      await page.route("**/api/v1/models/browse?**", (route) =>
        route.fulfill({
          json: {
            items:
              kind === "Model" ? [{ kind: "model", model }] : [{ kind: "multipart", multipart }],
            total: 1,
            next_cursor: null,
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          },
        }),
      );
      await page.route("**/api/v1/multipart-models/90", (route) =>
        route.fulfill({ json: multipart }),
      );
      await page.goto("/?c=maraio&type=all&sort=name-asc&favorites=true");
      const label = kind === "Model" ? model.name : multipart.name;
      const link = page
        .getByRole("main")
        .getByRole("link", { name: new RegExp(label) })
        .first();
      await expect(link).toBeVisible();
      const origin = page.url();
      const key = await page.evaluate(() => window.history.state.__TSR_key);
      await link.click();
      if (kind === "Model")
        await page
          .locator("#model-drawer")
          .getByRole("link", { name: "Open page", exact: true })
          .click();
      await expect(page.getByRole("heading", { name: label, exact: true })).toBeVisible();
      await page.getByRole("link", { name: "Back", exact: true }).click();

      await expect(page).toHaveURL(origin);
      await expect(link).toBeVisible();
      expect(await page.evaluate(() => window.history.state.__TSR_key)).toBe(key);
      await page.goForward();
      await expect(page.getByRole("heading", { name: label, exact: true })).toBeVisible();
    });
  }

  for (const viewport of ["desktop", "mobile"] as const) {
    test(`restores the nested gallery reading position on ${viewport}`, async ({ page }) => {
      if (viewport === "mobile") await page.setViewportSize({ width: 390, height: 844 });
      const models = Array.from({ length: 40 }, (_, index) =>
        aModelListItem({ id: index + 100, name: `Reading position ${index}` }),
      );
      models[20] = aModelListItem({ id: 1, name: "skadis_kitchen-roll_screw" });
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
      await page.goto("/?c=maraio&type=all&sort=name-asc");
      if (viewport === "desktop") await collapseNavigationSidebar(page);
      const link = page
        .getByRole("main")
        .getByRole("link", { name: /skadis_kitchen-roll_screw/ })
        .first();
      await scrollToLibraryEntry(page, link);
      let before = await link.evaluate((element) => ({
        top: element.getBoundingClientRect().top,
        offsets: Array.from(document.querySelectorAll("main, main .overflow-y-auto")).map(
          (node) => node.scrollTop,
        ),
      }));
      expect(Math.max(...before.offsets)).toBeGreaterThan(100);
      const box = await link.boundingBox();
      if (!box) throw new Error("Reading anchor has no visible box");
      // Navigate through the card body; its upper-left corner selects it.
      await link.click({ position: { x: box.width / 2, y: box.height / 2 } });
      const openPage = page
        .locator("#model-drawer")
        .getByRole("link", { name: "Open page", exact: true });
      await expect(openPage).toBeVisible();
      // The dock can change desktop columns. Record the actual departure layout.
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      before = await link.evaluate((element) => ({
        top: element.getBoundingClientRect().top,
        offsets: Array.from(document.querySelectorAll("main, main .overflow-y-auto")).map(
          (node) => node.scrollTop,
        ),
      }));
      await openPage.click();
      await expect(
        page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
      ).toBeVisible();
      await page
        .getByRole("link", {
          name: viewport === "mobile" ? "Back to Library" : "Back",
          exact: true,
        })
        .click();
      await expect(link).toBeVisible();
      await expect
        .poll(async () => link.evaluate((element) => element.getBoundingClientRect().top))
        .toBeCloseTo(before.top, 0);
      const offsets = await page
        .locator("main, main .overflow-y-auto")
        .evaluateAll((nodes) => nodes.map((node) => node.scrollTop));
      // Measured offscreen rows can change the absolute range; the same Model
      // must retain its exact viewport position rather than an obsolete pixel offset.
      expect(Math.max(...offsets)).toBeGreaterThan(100);
      await page.goForward();
      await expect(
        page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
      ).toBeVisible();
      await page.goBack();
      await expect(link).toBeVisible();
      await expect
        .poll(async () => link.evaluate((element) => element.getBoundingClientRect().top))
        .toBeCloseTo(before.top, 0);
    });
  }

  for (const recovery of ["available", "removed", "stale"] as const) {
    test(`bounds history reconstruction when its anchor is ${recovery}`, async ({ page }) => {
      await page.clock.install();
      const first = Array.from({ length: 20 }, (_, index) =>
        aModelListItem({ id: index + 100, name: `First page ${index}` }),
      );
      // Leave enough results below the anchor to keep the next-page sentinel offscreen.
      const second = Array.from({ length: 64 }, (_, index) =>
        aModelListItem({ id: index + 200, name: `Second page ${index}` }),
      );
      second[10] = aModelListItem({ id: 1, name: "skadis_kitchen-roll_screw" });
      await page.route("**/api/v1/models/1", (route) =>
        route.fulfill({ json: aModel({ id: 1, name: "skadis_kitchen-roll_screw", files: [] }) }),
      );
      let returning = false;
      let rejectedCursor = false;
      const restored: (string | null)[] = [];
      await page.route("**/api/v1/models/browse?**", (route) => {
        const cursor = new URL(route.request().url()).searchParams.get("cursor");
        if (returning) restored.push(cursor);
        if (returning && cursor === "second" && recovery === "stale") {
          rejectedCursor = true;
          return route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } });
        }
        const models = cursor ? second : first;
        return route.fulfill({
          json: {
            items: models
              .filter((model) => !(returning && recovery === "removed" && model.id === 1))
              .map((model) => ({ kind: "model", model })),
            total: first.length + second.length + 20,
            next_cursor: cursor ? "unvisited-third-page" : rejectedCursor ? "second-new" : "second",
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          },
        });
      });
      await page.goto("/?c=maraio&type=all&sort=name-asc");
      await scrollToEnd(page);
      const link = page
        .getByRole("main")
        .getByRole("link", { name: /skadis_kitchen-roll_screw/ })
        .first();
      await scrollToLibraryEntry(page, link);
      let before = await link.evaluate((node) => node.getBoundingClientRect().top);
      const box = await link.boundingBox();
      if (!box) throw new Error("Reading anchor has no visible box");
      // Navigate through the card body; its upper-left corner selects it.
      await link.click({ position: { x: box.width / 2, y: box.height / 2 } });
      const openPage = page
        .locator("#model-drawer")
        .getByRole("link", { name: "Open page", exact: true });
      await expect(openPage).toBeVisible();
      await page.clock.runFor(100);
      before = await link.evaluate((node) => node.getBoundingClientRect().top);
      await openPage.click();
      await expect(
        page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
      ).toBeVisible();
      // Flush the departure's animation frames and passive unsubscription before
      // crossing the five-minute Query GC deadline. A single clock jump can
      // otherwise run the unsubscription at the end of that jump and keep the
      // pages cached, so this case never exercises reconstruction.
      await page.clock.runFor(1_000);
      await page.clock.fastForward(301_000);
      returning = true;
      await page.getByRole("link", { name: "Back", exact: true }).click();
      if (recovery !== "removed") {
        await expect(link).toBeVisible();
        await expect
          .poll(async () => link.evaluate((node) => node.getBoundingClientRect().top))
          .toBeCloseTo(before, 0);
        // A transient match while only the first screen of rows has mounted
        // must survive the final window expansion, too.
        await expect(page.getByRole("main")).toHaveAttribute("aria-busy", "false");
        expect(await settledTop(link)).toBeCloseTo(before, 0);
      } else {
        await expect(
          page.getByText(
            "Your previous reading position could not be restored. Showing the start of this view.",
          ),
        ).toBeVisible();
        expect(await page.getByRole("main").evaluate((node) => node.scrollTop)).toBe(0);
      }
      expect(restored.filter((cursor) => cursor !== null)).toEqual(
        recovery === "stale" ? ["second", "second-new"] : ["second"],
      );
      expect(restored).not.toContain("unvisited-third-page");
    });
  }

  for (const kind of ["model", "multipart"] as const) {
    test(`preserves the gallery reading anchor after removing a confirmed favorite${kind === "multipart" ? " Multipart" : ""}`, async ({
      page,
    }) => {
      const models = Array.from({ length: 40 }, (_, index) =>
        aModelListItem({ id: index + 100, name: `Favorite ${index}`, starred: true }),
      );
      await page.route("**/api/v1/models/browse?**", (route) =>
        route.fulfill({
          json: {
            items: models.map((model) =>
              kind === "model"
                ? { kind: "model", model }
                : {
                    kind: "multipart",
                    multipart: aMultipartModel({ id: model.id, name: model.name, starred: true }),
                  },
            ),
            total: models.length,
            next_cursor: null,
            browse_revision: "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          },
        }),
      );
      await page.route("**/api/v1/models/124", (route) =>
        route.fulfill({ json: aModel({ id: 124, name: "Favorite 24", starred: true }) }),
      );
      const acknowledgement = Promise.withResolvers<void>();
      await page.route(
        `**/api/v1/${kind === "model" ? "models" : "multipart-models"}/124/star`,
        async (route) => {
          await acknowledgement.promise;
          await route.fulfill({
            json:
              kind === "model"
                ? { model_id: 124, starred: false }
                : { multipart_model_id: 124, starred: false },
          });
        },
      );
      await page.goto("/?c=maraio&type=all&sort=name-asc&favorites=true");
      const target = page
        .getByRole("main")
        .getByRole("link", { name: /Favorite 24/ })
        .first();
      const remove = page.getByRole(kind === "model" ? "menuitem" : "button", {
        name: "Remove Favorite 24 from favorites",
        exact: true,
      });
      await scrollToLibraryEntry(page, target);
      await target.evaluate((node) => {
        const main = node.closest("main")!;
        main.scrollTop += node.getBoundingClientRect().top - main.getBoundingClientRect().top;
      });
      await target.hover();
      if (kind === "model") await target.click({ button: "right" });
      const survivor = page
        .getByRole("main")
        .getByRole("link", { name: /Favorite 25/ })
        .first();
      await expect(survivor).toBeVisible();
      const before = await survivor.evaluate((node) => node.getBoundingClientRect().top);
      const box = await remove.boundingBox();
      if (!box) throw new Error("Favorite action has no visible box");
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await expect(target).toBeVisible();
      // Compare the same unhovered geometry; the next card can move under the pointer.
      await page.mouse.move(1, 1);
      acknowledgement.resolve();
      await expect(page.getByRole("main").getByRole("link", { name: /Favorite 24/ })).toHaveCount(
        0,
      );
      await expect
        .poll(async () => survivor.evaluate((node) => node.getBoundingClientRect().top))
        .toBeCloseTo(before, 0);
    });
  }

  for (const recovery of ["available", "removed", "stale"] as const) {
    test(`bounds automatic refresh when its anchor is ${recovery}`, async ({ page }) => {
      await page.clock.install();
      const first = Array.from({ length: 20 }, (_, index) =>
        aModelListItem({ id: 100 + index, name: `First ${index}` }),
      );
      // Keep the next-page sentinel offscreen while refresh restores the anchor,
      // and every card native (a total of 60 at most) so the inserted one mounts.
      const second = Array.from({ length: 39 }, (_, index) =>
        aModelListItem({ id: 200 + index, name: `Second ${index}` }),
      );
      let changed = false;
      let conflicts = 0;
      let removed: number | null = null;
      const refreshed: (string | null)[] = [];
      await page.route("**/api/v1/models/browse/revision", (route) =>
        route.fulfill({
          json: {
            browse_revision: changed ? "r2" : "r1",
            authorization_revision: "a1",
            geometry_revision: "g1",
          },
        }),
      );
      await page.route("**/api/v1/models/browse?**", (route) => {
        const cursor = new URL(route.request().url()).searchParams.get("cursor");
        if (changed) refreshed.push(cursor);
        if (changed && cursor && recovery === "stale" && conflicts++ === 0)
          return route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } });
        const models = cursor
          ? second
          : changed
            ? [aModelListItem({ id: 999, name: "Inserted" }), ...first]
            : first;
        return route.fulfill({
          json: {
            items: models
              .filter((model) => !(changed && model.id === removed))
              .map((model) => ({ kind: "model", model })),
            total: first.length + second.length + 1,
            next_cursor: cursor ? "unvisited-third" : changed ? "second-new" : "second-old",
            browse_revision: changed ? "r2" : "r1",
            authorization_revision: "a1",
            geometry_revision: null,
          },
        });
      });
      await page.goto("/?c=maraio&type=all&sort=name-asc");
      // Read into the second page but stay well short of the grid's foot: a
      // refresh re-reads the pages the reader loaded and never the third.
      await page
        .getByRole("main")
        .getByRole("link", { name: /First 19/ })
        .first()
        .scrollIntoViewIfNeeded();
      await page
        .getByRole("main")
        .getByRole("link", { name: /Second 0/ })
        .first()
        .scrollIntoViewIfNeeded();
      const bookmark = await page.getByRole("main").evaluate((main) => {
        const bounds = main.getBoundingClientRect();
        const anchor = Array.from(main.querySelectorAll<HTMLElement>("[data-library-entry]")).find(
          (node) => {
            const rect = node.getBoundingClientRect();
            return rect.bottom > bounds.top && rect.top < bounds.bottom;
          },
        );
        if (!anchor?.dataset.libraryEntry) throw new Error("No visible reading anchor");
        return { key: anchor.dataset.libraryEntry, top: anchor.getBoundingClientRect().top };
      });
      if (recovery === "removed") removed = Number(bookmark.key.split("/").at(-1));
      changed = true;
      await page.clock.fastForward(31_000);
      const refresh = page.getByRole("button", { name: "Refresh library", exact: true });
      await expect(refresh).toBeHidden();
      await page.clock.runFor(1000);
      const expectedReads =
        recovery === "stale" ? [null, "second-new", null, "second-new"] : [null, "second-new"];
      if (recovery === "stale") {
        await expect.poll(() => refreshed).toEqual([null, "second-new"]);
        await page.clock.runFor(4000);
      }
      if (recovery !== "removed") {
        // The coherent old snapshot keeps this anchor in place while refresh is
        // pending. Prove fresh pages published before checking its new position.
        await expect.poll(() => refreshed).toEqual(expectedReads);
        await expect(
          page
            .getByRole("main")
            .getByRole("link", { name: /Inserted/ })
            .first(),
        ).toBeAttached();
        const anchor = page.locator(`[data-library-entry="${bookmark.key}"]`).first();
        // Grid rows can have fractional heights. Restore the same card within
        // one CSS pixel rather than requiring a particular subpixel rounding.
        await expect
          .poll(async () =>
            Math.abs(
              (await anchor.evaluate((node) => node.getBoundingClientRect().top)) - bookmark.top,
            ),
          )
          .toBeLessThanOrEqual(1);
      } else
        await expect(
          page.getByText(
            "Your previous reading position could not be restored. Showing the start of this view.",
          ),
        ).toBeVisible();
      expect(refreshed).toEqual(expectedReads);
    });
  }
});
