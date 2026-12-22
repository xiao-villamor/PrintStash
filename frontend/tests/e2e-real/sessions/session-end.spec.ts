/** A session that ends under a person's hands sends them to sign in and back to their page. */
import type { Administrator } from "./administrator";
import { expect, test, type Page } from "./fixtures";
import { draftDescription, expectSignedInAs, fillSignIn, openModel, save, signIn } from "./steps";

const DRAFT = "Half of what I wanted to say";

async function draftOnModel(administrator: Administrator, page: Page) {
  const member = await administrator.member("member");
  const collection = await administrator.collection("shared");
  await administrator.allowCollection(collection, member, "edit");
  const model = await administrator.model(collection);
  await signIn(page, member);
  await openModel(page, model);
  return { member, model, editor: await draftDescription(page, DRAFT) };
}

const expireSession = (page: Page) => page.context().clearCookies({ name: "printstash_session" });

async function expectSentToSignIn(page: Page) {
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeEnabled();
  await expect(page.getByRole("status").filter({ hasText: "Session expired" })).toBeVisible();
}

test.describe("a session that ends during an edit", () => {
  for (const cause of ["expires", "is revoked by an administrator"] as const)
    test(`a session that ${cause} during an edit leads back to the same Model`, async ({
      administrator,
      page,
    }) => {
      const { member, model, editor } = await draftOnModel(administrator, page);
      if (cause === "expires") {
        await expireSession(page);
        await save(editor);
      } else await administrator.endSessions(member);
      await expectSentToSignIn(page);
      expect((await administrator.readModel(model.id)).description).toBeNull();

      await fillSignIn(page, member);
      for (const visit of ["the return", "a reload"]) {
        await expect(page, visit).toHaveURL(new RegExp(`/models/${model.id}$`));
        await expect(page.getByRole("heading", { name: model.name, exact: true })).toBeVisible();
        await expectSignedInAs(page, member);
        await page.reload();
      }
      await save(await draftDescription(page, DRAFT));
      await expect(page.getByText("Model updated")).toBeVisible();
      expect((await administrator.readModel(model.id)).description).toBe(DRAFT);
    });

  test("text typed before the session ended is kept or declared lost", async ({
    administrator,
    page,
  }) => {
    test.fail(true, "The draft is discarded and neither the sign-in form nor the Model says so.");
    const { member, model, editor } = await draftOnModel(administrator, page);
    await expireSession(page);
    await save(editor);
    await expectSentToSignIn(page);
    const declared = page.getByText(
      /(unsaved|not saved|draft|changes).*(lost|discarded|not kept)/i,
    );
    const declaredAtSignIn = await declared.isVisible();
    await fillSignIn(page, member);
    await expect(page.getByRole("heading", { name: model.name, exact: true })).toBeVisible();
    if (!declaredAtSignIn)
      await expect(declared.or(page.getByText(DRAFT, { exact: true }))).toBeVisible();
  });
});
