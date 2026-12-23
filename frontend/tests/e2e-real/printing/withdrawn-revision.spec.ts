/** What a page sends to a printer is what it shows, whatever another page did to it meanwhile. */
import type { Locator, Page } from "@playwright/test";
import { expect, test as base } from "../installations/fixtures";
import { addRevision, chooseRevision, revisionPicker } from "../library-inspector";
import { gcodeFor } from "../util";
import {
  OPERATOR,
  addToQueue,
  commands,
  drain,
  importPlate,
  job,
  jobs,
  openWorkshop,
  preparePrint,
  printerBytes,
  recentRow,
  sent,
  type Workshop,
} from "./workshop";

type Pages = {
  shop: Workshop;
  dialog: Locator;
  otherPage: Page;
  modelId: number;
  candidate: Buffer;
  recommended: Buffer;
};

const test = base.extend<{ pages: Pages }>({
  pages: async ({ site }, use) => {
    const shop = await openWorkshop(site, ["--print-seconds=3"]);
    const plate = await importPlate(shop.page, "two-pages");
    const candidate = Buffer.from(gcodeFor("two-pages-candidate"));
    await addRevision(
      shop.page,
      plate.modelId,
      { name: "two-pages-candidate.gcode", mimeType: "text/plain", buffer: candidate },
      { revision_label: "Candidate", is_recommended: "false" },
    );
    const otherPage = await site.signIn(shop.installation, OPERATOR);
    await otherPage.goto(`/models/${plate.modelId}?tab=revisions`);
    const dialog = await preparePrint(shop, plate);
    await use({
      shop,
      dialog,
      otherPage,
      modelId: plate.modelId,
      candidate,
      recommended: plate.bytes,
    });
  },
});

async function revisionAction(page: Page, revision: number, action: string) {
  await page
    .getByRole("list", { name: "Revisions" })
    .getByRole("button", { name: new RegExp(`^Rev ${revision}\\b`) })
    .click();
  await page.getByRole("button", { name: `More actions for Rev ${revision}` }).click();
  await page.getByRole("menuitem", { name: action, exact: true }).click();
}

async function withdraw(page: Page, modelId: number, revision: number) {
  await revisionAction(page, revision, "Move to trash");
  const deleted = page.waitForResponse(
    (response) =>
      response.request().method() === "DELETE" &&
      new URL(response.url()).pathname.startsWith(`/api/v1/models/${modelId}/files/`),
  );
  await page
    .getByRole("dialog", { name: "Delete revision?" })
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  expect((await deleted).ok()).toBe(true);
}

test.describe("Withdrawn Revision", () => {
  test("a print dialog refuses the Revision another page withdrew", async ({ pages }) => {
    const { shop, dialog, otherPage, modelId } = pages;
    await chooseRevision(shop.page, dialog, /^Rev 2 · Candidate/);

    await withdraw(otherPage, modelId, 2);
    await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();

    await expect(dialog.getByRole("alert")).toBeVisible();
    expect(await jobs(shop)).toEqual([]);
    expect(commands(shop)).toEqual([]);
  });

  test("a queued Revision that another page withdrew never reaches the printer", async ({
    pages,
  }) => {
    const { shop, dialog, otherPage, modelId } = pages;
    await drain(shop, true);
    await chooseRevision(shop.page, dialog, /^Rev 2 · Candidate/);
    const added = await addToQueue(shop.page, dialog);
    expect(added.status(), await added.text()).toBe(201);
    const queued = await added.json();

    await withdraw(otherPage, modelId, 2);
    await drain(shop, false);

    await expect
      .poll(() => job(shop, queued.id), { timeout: 45_000 })
      .toMatchObject({ state: "failed", error: "revision_unavailable", started_at: null });
    await expect(await recentRow(shop, queued)).toContainText(/failed/i);
    expect(commands(shop)).toEqual([]);
  });

  test(
    "a print dialog sends the Revision it shows after another one is recommended",
    { tag: "@pr-smoke" },
    async ({ pages }) => {
      const { shop, dialog, otherPage, recommended } = pages;
      await expect(revisionPicker(dialog)).toContainText("Rev 1 · Recommended");

      await revisionAction(otherPage, 2, "Set as recommended");
      await expect(
        otherPage
          .getByRole("list", { name: "Revisions" })
          .getByRole("button", { name: /^Rev 2\b/ }),
      ).toContainText("Recommended");
      await expect(revisionPicker(dialog)).toContainText("Rev 1");
      const added = await addToQueue(shop.page, dialog);
      expect(added.status(), await added.text()).toBe(201);
      const { remote_filename: file } = await added.json();
      await expect.poll(() => commands(shop), { timeout: 30_000 }).toEqual(sent(file));
      expect(await printerBytes(shop, file)).toEqual(recommended);
    },
  );
});
