/**
 * Two people share a browser. What one of them started, and what one of them typed,
 * must never reach the other or be stored in the other's name.
 */
import type { Admin } from "../harness/installation";
import type { Administrator } from "./administrator";
import { expect, test, type Page } from "./fixtures";
import {
  draftDescription,
  draftQueueJob,
  expectSignedInAs,
  fillSignIn,
  holdAnswer,
  openModel,
  openTasks,
  recordWrites,
  save,
  signIn,
  signOut,
  startUpload,
  startUploads,
} from "./steps";

async function twoEditors(administrator: Administrator) {
  const first = await administrator.member("first");
  const second = await administrator.member("second");
  const collection = await administrator.collection("shared");
  for (const member of [first, second])
    await administrator.allowCollection(collection, member, "edit");
  return { first, second, collection };
}

async function switchInAnotherTab(page: Page, next: Admin): Promise<Page> {
  const other = await page.context().newPage();
  await other.goto("/");
  await signOut(other);
  await fillSignIn(other, next);
  await expectSignedInAs(other, next);
  return other;
}

async function expectNoTraceOf(texts: string[], page: Page, account: Admin) {
  for (const visit of ["the same page", "a reload"]) {
    await expect(await openTasks(page), visit).toBeVisible();
    for (const text of texts) await expect(page.getByText(text), visit).toHaveCount(0);
    await page.reload();
    await expectSignedInAs(page, account);
  }
}

test.describe("an account change with work pending", () => {
  test(
    "files still waiting to be uploaded are not sent by the next account",
    { tag: "@pr-smoke" },
    async ({ administrator, page }) => {
      const { first, second, collection } = await twoEditors(administrator);
      const names = [administrator.name("upload"), administrator.name("upload")];
      await signIn(page, first);
      const held = await holdAnswer(page, "POST", /^\/api\/v1\/artifact-uploads$/);
      await startUploads(page, names, collection.path);
      expect((await held.answered).status).toBe(201);

      await signOut(page);
      const writes = recordWrites(page);
      await fillSignIn(page, second);
      await expectSignedInAs(page, second);
      await held.release();

      await expectNoTraceOf(names, page, second);
      expect(writes.filter((write) => write.includes("/artifact-uploads"))).toEqual([]);
      expect(await administrator.writesBy(second)).toEqual([]);
      for (const name of names) expect(await administrator.modelNames()).not.toContain(name);
    },
  );

  test("an upload accepted before its owner signed out stays the owner's", async ({
    administrator,
    page,
  }) => {
    const { first, second } = await twoEditors(administrator);
    const own = await administrator.collection("private");
    await administrator.allowCollection(own, first, "edit");
    const name = administrator.name("upload");
    await signIn(page, first);
    const held = await holdAnswer(page, "POST", /^\/api\/v1\/artifact-uploads\/[^/]+\/finalize$/);
    await startUpload(page, name, own.path);
    expect((await held.answered).status).toBe(200);

    await signOut(page);
    await fillSignIn(page, second);
    await expectSignedInAs(page, second);
    await held.release();
    await expect.poll(() => administrator.modelNames()).toContain(name);

    await expectNoTraceOf([name, own.path], page, second);
    expect(await administrator.writesBy(second)).toEqual([]);

    await signOut(page);
    await signIn(page, first);
    await page.goto(`/?c=${encodeURIComponent(own.path)}`);
    await expect(page.getByRole("main").getByText(name, { exact: true })).toBeVisible();
  });

  test("an edit answered after another tab changed account stays the first one's", async ({
    administrator,
    page,
  }) => {
    const { first, second, collection } = await twoEditors(administrator);
    const model = await administrator.model(collection);
    const text = "Print with four walls";
    await signIn(page, first);
    await openModel(page, model);
    const editor = await draftDescription(page, text);
    const held = await holdAnswer(page, "PATCH", new RegExp(`^/api/v1/models/${model.id}$`));
    await save(editor);
    expect((await held.answered).status).toBe(200);

    const writes = recordWrites(page);
    await switchInAnotherTab(page, second);
    await expectSignedInAs(page, second);
    await held.release();
    await expect(page.getByText(text, { exact: true })).toBeVisible();
    await expect(editor).toHaveCount(0);
    await expect(page.getByText("Model updated")).toHaveCount(0);

    await page.reload();
    await expectSignedInAs(page, second);
    expect(writes.filter((write) => write.includes("/models/"))).toEqual([]);
    expect((await administrator.readModel(model.id)).description).toBe(text);
    expect(await administrator.writesBy(first)).toContainEqual({
      action: "update",
      resource: "models",
      resourceId: model.id,
    });
    expect(await administrator.writesBy(second)).toEqual([]);
  });

  test(
    "a print queued as another tab changed account is queued once, by the first",
    { tag: "@pr-smoke" },
    async ({ administrator, page }) => {
      const { first, second, collection } = await twoEditors(administrator);
      const model = await administrator.model(collection);
      const printer = await administrator.printer();
      await administrator.allowPrinter(printer, first, "print");
      await signIn(page, first);
      const dialog = await draftQueueJob(page, printer, model);
      const held = await holdAnswer(page, "POST", /^\/api\/v1\/fleet\/queue$/);
      await dialog.getByRole("button", { name: "Add to queue" }).click();
      const answer = await held.answered;
      expect(answer.status, answer.body).toBe(201);

      const writes = recordWrites(page);
      await switchInAnotherTab(page, second);
      await held.release();
      await expectSignedInAs(page, second);
      for (const visit of ["the same page", "a reload"]) {
        await expect(page.getByText(printer.name), visit).toHaveCount(0);
        await expect(page.getByText("Added to fleet queue"), visit).toHaveCount(0);
        await page.reload();
        await expectSignedInAs(page, second);
      }
      expect(writes.filter((write) => write.includes("/fleet/"))).toEqual([]);
      expect(await administrator.queuedBy(first)).toHaveLength(1);
      expect(await administrator.writesBy(second)).toEqual([]);
    },
  );

  test("a draft left in one tab is not sent by the account of another", async ({
    administrator,
    page,
  }) => {
    const { first, second, collection } = await twoEditors(administrator);
    const model = await administrator.model(collection);
    const draft = "Do not share this note";
    await signIn(page, first);
    await openModel(page, model);
    const editor = await draftDescription(page, draft);
    const writes = recordWrites(page);

    const other = await page.context().newPage();
    await other.goto("/");
    await signOut(other);
    await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
    const identity = await holdAnswer(other, "GET", /^\/api\/v1\/auth\/me$/);
    await fillSignIn(other, second);
    expect((await identity.answered).status).toBe(200);
    await expect(page.getByText(draft)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Save changes" })).toHaveCount(0);
    await identity.release();

    await expectSignedInAs(page, second);
    await expect(editor).toHaveCount(0);
    await openModel(page, model);
    const own = await draftDescription(page, "");
    await expect(own.getByRole("textbox", { name: "Description", exact: true })).toHaveValue("");
    expect(writes.filter((write) => write.includes("/models/"))).toEqual([]);
    expect((await administrator.readModel(model.id)).description).toBeNull();
    expect(await administrator.writesBy(second)).toEqual([]);
  });
});
