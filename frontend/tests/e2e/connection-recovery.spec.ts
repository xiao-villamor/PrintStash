/** Screens that were loading when the server went away finish by themselves once it answers. */
import { expect, test, type BrowserContext } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();
test.use({ serviceWorkers: "block" });

/** Stops the API behind a page that has its code, as a restarting server does. */
async function stopServer(context: BrowserContext, status: 502 | null): Promise<() => void> {
  let stopped = true;
  await context.route("**/api/**", (route) => {
    if (!stopped) return route.fallback();
    if (status === null) return route.abort("connectionrefused");
    return route.fulfill({ status, contentType: "text/html", body: "<h1>Bad Gateway</h1>" });
  });
  return () => {
    stopped = false;
  };
}

test.describe("a server that restarts while a screen loads", () => {
  for (const { outage, status } of [
    { outage: "connections are refused", status: null },
    { outage: "the proxy answers 502", status: 502 },
  ] as const) {
    test(`completes the Library when ${outage}`, async ({ page, context }) => {
      const startServer = await stopServer(context, status);
      await page.goto("/");
      const main = page.getByRole("main");
      await expect(main.getByText("Could not load Models.")).toBeVisible();
      await expect(main.getByRole("button", { name: "Retry" }).first()).toBeVisible();

      startServer();

      await expect(
        main.getByRole("link", { name: /skadis_kitchen-roll_screw/ }).first(),
      ).toBeVisible({
        timeout: 20_000,
      });
      await expect(main.getByText("Could not load Models.")).toHaveCount(0);
    });
  }
});
