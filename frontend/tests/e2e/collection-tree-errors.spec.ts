/** A collection read failure fits the sidebar and keeps its retry in place. */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();
test.use({ serviceWorkers: "block" });

test.describe("Collection tree load errors", () => {
  test("keeps a collection load error actionable through a retry at the narrow pane width", async ({
    page,
  }, testInfo) => {
    const retryResponse = Promise.withResolvers<void>();
    let recover = false;
    await page.addInitScript(() => {
      sessionStorage.setItem("ps-filter-all-expanded", "false");
      localStorage.setItem("ps-sidebar-width", "240");
      localStorage.setItem("printstash.collections-pane.1", "open");
    });
    await page.route(
      (url) => url.pathname === "/api/v1/outliner/collections",
      async (route) => {
        if (recover) {
          await retryResponse.promise;
          await route.fallback();
        } else {
          await route.fulfill({ status: 503, json: { detail: "Unavailable" } });
        }
      },
    );

    await page.goto("/");
    const library = page.getByRole("complementary", { name: "Library" });
    const retry = library.getByRole("button", { name: "Retry", exact: true });
    // The first read fails, the query retries once, then the error shows.
    await expect(retry).toBeVisible({ timeout: 20_000 });
    if (process.env.PRINTSTASH_CAPTURE) {
      await library.screenshot({ path: testInfo.outputPath("collection-tree-error.png") });
    }
    // Retry follows the cause inside the narrow pane rather than below a boxed message.
    const alert = library.getByRole("alert");
    const alertBox = (await alert.boundingBox())!;
    const retryBox = (await retry.boundingBox())!;
    const paneBox = (await library.boundingBox())!;
    expect(alertBox.height).toBeLessThanOrEqual(40);
    expect(retryBox.y + retryBox.height).toBeLessThanOrEqual(alertBox.y + alertBox.height);
    expect(retryBox.x + retryBox.width).toBeLessThanOrEqual(paneBox.x + paneBox.width);
    await expect(alert).toContainText("Could not load collections.");
    recover = true;
    await retry.focus();
    await page.keyboard.press("Enter");
    try {
      await expect(retry).toBeDisabled();
      await expect(alert).toBeVisible();
    } finally {
      retryResponse.resolve();
    }
    await expect(alert).toHaveCount(0);
    await expect(library.getByRole("button", { name: "Library", exact: true })).toBeVisible();
  });
});
