/** Cancelling a filtered collection link must survive reload and browser history. */
import { setTimeout as latency } from "node:timers/promises";
import { journey, parseSeed } from "../../../scripts/library-journey";
import { expect, test } from "../helpers";
import { collapseNavigationSidebar } from "../util";
import { probeServicesOnFailure } from "./services";

test.describe("Library navigation", () => {
  probeServicesOnFailure();

  test("dismissed collection creation stays closed", async ({ page }) => {
    const seed = parseSeed(process.env.LIBRARY_SEED ?? "");
    const plan = journey(seed, process.env.LIBRARY_MINIMAL === "1");
    const name = "exploration" + seed;
    const created = await page.request.post("/api/v1/collections", { data: { name } });
    expect(created.status()).toBe(201);
    const { id }: { id: number } = await created.json();
    const dialog = page.getByRole("dialog", { name: "New collection", exact: true });
    const main = page.getByRole("main");
    const errors: string[] = [];
    let writes = 0;
    let cancelled = false;
    page.on("pageerror", () => errors.push("page"));
    page.on("response", (response) => {
      if (response.status() >= 400) errors.push("http-" + response.status());
    });
    page.on("requestfailed", (request) => {
      if (!request.failure()?.errorText.includes("ERR_ABORTED")) errors.push("network");
    });
    page.on("request", (request) => {
      if (
        cancelled &&
        !["GET", "OPTIONS", "HEAD"].includes(request.method()) &&
        /^\/api\/v1\/(collections|models|printers)(\/|$)/.test(new URL(request.url()).pathname)
      )
        writes++;
    });
    await page.route("**/api/v1/models/browse**", async (route) => {
      await latency(plan.delay);
      await route.continue();
    });
    const filtered = async () => {
      await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
      await expect(main).toHaveAttribute("aria-busy", "false");
      await expect(page.getByText("File type: G-code", { exact: true })).toBeVisible();
      await expect(page).toHaveURL(
        (url) =>
          url.searchParams.get("c") === name &&
          url.searchParams.get("cid") === String(id) &&
          url.searchParams.get("file_type") === "gcode",
      );
    };
    await page.goto("/?type=all&sort=date-desc");
    await collapseNavigationSidebar(page);
    const origin = page.url();
    for (const action of plan.actions) {
      switch (action) {
        case "reload-root":
          await page.reload();
          await collapseNavigationSidebar(page);
          break;
        case "history-root":
          await page.goto("/?type=all&sort=name-asc");
          await collapseNavigationSidebar(page);
          await page.goBack();
          await expect(page).toHaveURL(origin);
          break;
        case "link":
          await page.goto(`/?c=${name}&file_type=gcode&newCollection=1&sort=name-asc`);
          await expect(dialog.getByRole("textbox", { name: "Name" })).toBeFocused();
          await filtered();
          break;
        case "cancel":
          cancelled = true;
          await page.keyboard.press("Escape");
          await expect(dialog).toHaveCount(0);
          await collapseNavigationSidebar(page);
          await filtered();
          break;
        case "back":
          await page.goBack();
          await expect(page).toHaveURL(origin);
          break;
        case "forward":
          await page.goForward();
          await filtered();
          await expect(dialog).toHaveCount(0);
          break;
        case "reload":
          await page.reload();
          await filtered();
          expect(errors).toEqual([]);
          expect(writes).toBe(0);
          await test.step("Check cancelled dialog", async () => {
            await expect(dialog).toHaveCount(0, { timeout: 2500 });
          });
          await expect(page).toHaveURL((url) => !url.searchParams.has("newCollection"));
          await collapseNavigationSidebar(page);
          break;
      }
    }
    expect(writes).toBe(0);
    expect(errors).toEqual([]);
  });
});
