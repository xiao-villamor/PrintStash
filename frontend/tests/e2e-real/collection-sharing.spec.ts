/**
 * Sharing a Collection and answering a print request.
 *
 * The visitor has no account: the link is all they hold. The owner stays in charge,
 * so a request becomes a print only through Prepare print, and a revoked link stops
 * answering at once.
 */
import type { Browser, Page } from "@playwright/test";
import type { PrinterRead } from "@/types";
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, ingestModelFixture } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;

async function withVisitor(browser: Browser, use: (page: Page) => Promise<void>) {
  const context = await browser.newContext(DESKTOP_CHROMIUM);
  try {
    await use(await context.newPage());
  } finally {
    await context.close();
  }
}

async function addPrinter(page: Page, name: string): Promise<PrinterRead> {
  const response = await page.request.post("/api/v1/printers", {
    data: { name, provider: "moonraker", moonraker_url: emulator },
  });
  expect(response.status()).toBe(201);
  return response.json();
}

async function shareCollection(page: Page, collection: string): Promise<string> {
  await page.goto(`/?c=${encodeURIComponent(collection)}`);
  await page.waitForURL((url) => url.searchParams.has("cid"));
  await collapseNavigationSidebar(page);
  await expect(page.getByRole("heading", { name: collection, level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Share collection" }).click();
  const dialog = page.getByRole("dialog", { name: `Share collection “${collection}”` });
  const switches = dialog.getByRole("switch");
  await expect(switches).toHaveCount(3);
  const positions = () =>
    switches.evaluateAll((items) =>
      items.map((item) => {
        if (!(item instanceof HTMLButtonElement)) throw new Error("Missing switch button");
        return item.offsetLeft;
      }),
    );
  const before = await positions();
  expect(new Set(before).size).toBe(1);
  await dialog.getByRole("switch", { name: "Allow print requests" }).click();
  expect(await positions()).toEqual(before);
  await dialog.getByRole("button", { name: "Create link" }).click();
  const link = dialog.locator("input[readonly]");
  await expect(link).toBeVisible();
  return link.inputValue();
}

async function askForPrint(visitor: Page, link: string, model: string): Promise<string> {
  await visitor.goto(link);
  await visitor.getByRole("link", { name: model, exact: true }).click();
  await visitor.getByRole("button", { name: "Ask for a print" }).click();
  const form = visitor.getByRole("dialog", { name: "Ask for a print" });
  await form.getByLabel("Your name").fill("Noa");
  await form.getByLabel("Quantity").fill("2");
  await form.getByRole("button", { name: "Send request" }).click();
  const sent = visitor.getByRole("dialog", { name: "Request sent" });
  await sent.getByRole("link", { name: "Open status page" }).click();
  await expect(visitor.locator("[aria-current=step]")).toHaveText("Received");
  return visitor.url();
}

test.describe("shared collections", () => {
  test("carries a visitor's request to a queued print", async ({ page, browser }) => {
    const name = `shared-${Date.now()}`;
    const printer = await addPrinter(page, name);
    try {
      await ingestModelFixture(page, name, "gcode", { collection: name });
      const link = await shareCollection(page, name);
      await withVisitor(browser, async (visitor) => {
        const status = await askForPrint(visitor, link, name);

        await page.goto("/requests");
        await page.getByRole("button", { name: new RegExp(`^${name} Noa`) }).click();
        await page.getByRole("dialog", { name }).getByRole("button", { name: "Accept" }).click();
        const prepare = page.getByRole("dialog", { name: "Prepare print" });
        await expect(prepare.getByRole("spinbutton", { name: "Copies" })).toHaveValue("2");
        const linked = page.waitForResponse(
          (response) =>
            response.request().method() === "POST" &&
            /\/print-requests\/\d+\/jobs$/.test(new URL(response.url()).pathname),
        );
        await prepare.getByRole("button", { name: "Add to queue", exact: true }).click();
        const answer = await linked;
        expect(answer.status()).toBe(200);
        expect((await answer.json()).jobs).toHaveLength(2);

        await page.goto("/requests");
        await page.getByRole("button", { name: new RegExp(`^${name} Noa`) }).click();
        await page
          .getByRole("dialog", { name })
          .getByRole("button", { name: "Mark ready" })
          .click();
        await expect(page.getByRole("dialog", { name }).getByText("Ready")).toBeVisible();
        await visitor.goto(status);
        await expect(visitor.locator("[aria-current=step]")).toHaveText("Ready");
      });
    } finally {
      expect((await page.request.delete(`/api/v1/printers/${printer.id}`)).ok()).toBe(true);
    }
  });

  test("preserves the filtered list when returning from a model", async ({ page, browser }) => {
    const name = `fittings-${Date.now()}`;
    const model = "Gauge Ø 10.0 mm · STL";
    await ingestModelFixture(page, model, "stl", { collection: name });
    const link = await shareCollection(page, name);
    await withVisitor(browser, async (visitor) => {
      await visitor.goto(link);
      const grid = visitor.getByRole("button", { name: "Grid view" });
      const list = visitor.getByRole("button", { name: "List view" });
      await expect(grid).toHaveAttribute("aria-pressed", "true");
      await list.click();
      const search = visitor.getByRole("searchbox");
      await search.fill("Gauge");
      await search.press("Enter");
      await expect(visitor).toHaveURL((url) => url.searchParams.get("q") === "Gauge");
      await visitor.getByRole("link", { name: model, exact: true }).click();
      await visitor.getByRole("link", { name, exact: true }).click();
      await expect(search).toHaveValue("Gauge");
      await expect(list).toHaveAttribute("aria-pressed", "true");
      await grid.click();
      await expect(grid).toHaveAttribute("aria-pressed", "true");
      await expect(visitor.getByRole("link", { name: model, exact: true })).toBeVisible();
    });
  });

  test("a revoked link stops answering", async ({ page, browser }) => {
    const name = `revoked-${Date.now()}`;
    const modelName = `Gauge ${name}`;
    await ingestModelFixture(page, modelName, "stl", { collection: name });
    const link = await shareCollection(page, name);
    await withVisitor(browser, async (visitor) => {
      await visitor.goto(link);
      const model = visitor.getByRole("link", { name: modelName, exact: true });
      await model.click();
      await expect(visitor.getByRole("heading", { name: modelName, exact: true })).toBeVisible();
      await visitor.getByRole("link", { name, exact: true }).click();
      await expect(model).toBeVisible();
      await page.getByRole("dialog").getByRole("button", { name: "Revoke" }).click();
      await expect(page.getByText("No share links yet.")).toBeVisible();
      await visitor.reload();
      await expect(visitor.getByText("Share unavailable")).toBeVisible();
    });
  });
});
