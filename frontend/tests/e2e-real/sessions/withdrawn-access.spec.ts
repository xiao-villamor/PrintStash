/** Access that an administrator withdraws stops at once, also on a page that is open. */
import type { ModelRead } from "@/types";
import type { Administrator, Place } from "./administrator";
import { expect, test, type Page } from "./fixtures";
import {
  draftDescription,
  draftQueueJob,
  expectSignedInAs,
  followConnections,
  holdReads,
  openModel,
  save,
  signIn,
} from "./steps";

async function memberWithCollection(administrator: Administrator, role: "edit" | "admin") {
  const member = await administrator.member("member");
  const collection = await administrator.collection("shared");
  await administrator.allowCollection(collection, member, role);
  return { member, collection, model: await administrator.model(collection) };
}

const REFUSED = /permission|not allow/i;
const messages = (page: Page) => page.getByRole("region", { name: /^Messages/ }).locator("li");

async function openCollection(page: Page, collection: Place, model: ModelRead) {
  const connections = followConnections(page, "/api/v1/events/ws");
  await page.goto(`/?c=${encodeURIComponent(collection.path)}`);
  await expect(page.getByRole("main").getByText(model.name, { exact: true })).toBeVisible();
  await expect.poll(() => connections.opened - connections.closed).toBe(1);
  return connections;
}

test.describe("access withdrawn from an open page", () => {
  test("an open Model refuses the next save, then leaves the screen", async ({
    administrator,
    page,
  }) => {
    const { member, collection, model } = await memberWithCollection(administrator, "edit");
    await signIn(page, member);
    const connections = followConnections(page, "/api/v1/events/ws");
    await openModel(page, model);
    const editor = await draftDescription(page, "Too late");
    await expect.poll(() => connections.opened).toBeGreaterThan(0);
    const { closed } = connections;
    const releaseReads = await holdReads(page);

    await administrator.denyCollection(collection, member);
    await expect.poll(() => connections.closed).toBeGreaterThan(closed);
    await save(editor);
    await expect(messages(page)).toContainText(REFUSED);
    releaseReads();

    for (const visit of ["the same page", "a reload"]) {
      await expect(page.getByRole("heading", { name: "Model not found" }), visit).toBeVisible();
      await expect(page.getByText(model.name), visit).toHaveCount(0);
      await page.reload();
    }
    expect((await administrator.readModel(model.id)).description).toBeNull();
    expect(await administrator.writesBy(member)).toEqual([]);
  });

  test("an open Collection leaves the screen by itself", async ({ administrator, page }) => {
    const { member, collection, model } = await memberWithCollection(administrator, "edit");
    await signIn(page, member);
    await openCollection(page, collection, model);

    await administrator.denyCollection(collection, member);
    for (const visit of ["the same page", "a reload"]) {
      await expect(page.getByText("Collection unavailable"), visit).toBeVisible();
      await expect(page.getByText(model.name), visit).toHaveCount(0);
      await page.reload();
    }
  });

  test("an open Collection refuses the next change", async ({ administrator, page }) => {
    const { member, collection, model } = await memberWithCollection(administrator, "admin");
    const name = administrator.name("late");
    await signIn(page, member);
    await openCollection(page, collection, model);
    await holdReads(page);
    await page
      .getByRole("main")
      .getByRole("button", { name: "New collection", exact: true })
      .click();
    const dialog = page.getByRole("dialog", { name: "New collection", exact: true });
    const field = dialog.getByRole("textbox", { name: "Name", exact: true });
    await field.fill(name);

    await administrator.denyCollection(collection, member);
    await field.press("Enter");
    await expect(dialog.getByRole("alert").or(messages(page))).toContainText(REFUSED);
    expect(await administrator.collectionNames()).not.toContain(name);
    expect(await administrator.writesBy(member)).toEqual([]);
  });

  test(
    "an open printer goes silent, then refuses the next print",
    { tag: "@pr-smoke" },
    async ({ administrator, page }) => {
      const { member, model } = await memberWithCollection(administrator, "edit");
      const printer = await administrator.printer();
      await administrator.allowPrinter(printer, member, "control");
      await signIn(page, member);
      const connections = followConnections(page, `/api/v1/printers/${printer.id}/ws`);
      const dialog = await draftQueueJob(page, printer, model);
      await expect(page.getByText("Moonraker · Live")).toBeVisible();

      await administrator.denyPrinter(printer, member);
      await expect.poll(() => connections.closed).toBe(1);
      await administrator.heat(170);
      await dialog.getByRole("button", { name: "Add to queue" }).click();
      const refusal = dialog.getByRole("alert").filter({ hasText: /^Your role does not allow/ });
      await expect(refusal).toBeVisible();
      await expect(page.getByText("Moonraker · Live")).toHaveCount(0);
      await expect(page.getByText("170 °C")).toHaveCount(0);

      await page.reload();
      await expectSignedInAs(page, member);
      await expect(page.getByText(printer.name)).toHaveCount(0);
      expect(connections).toEqual({ opened: 1, closed: 1 });
      expect(await administrator.queuedBy(member)).toEqual([]);
      expect(await administrator.writesBy(member)).toEqual([]);
    },
  );
});
