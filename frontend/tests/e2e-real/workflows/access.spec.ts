/** A person sees a collection exactly while somebody lets them. */
import { createUser, grantCollection, ingestModelFixture, openCollectionAccess } from "../util";
import { expect, test } from "./workflow";

test.describe("access", () => {
  test("lasts exactly as long as its grant", async ({ workflow }) => {
    const shared = `shared-${workflow.run}`;
    const closed = `private-${workflow.run}`;
    const guest = { username: `guest-${workflow.run}`, password: `guest-pass-${workflow.run}` };
    const page = await workflow.signIn(workflow.admin);
    for (const collection of [shared, closed]) {
      const created = await page.request.post("/api/v1/collections", {
        data: { name: collection },
      });
      expect(created.status()).toBe(201);
      await ingestModelFixture(page, `${collection}-part`, "gcode", { collection });
    }

    await workflow.step(page, "Create the second user", () => createUser(page, guest));
    const theirs = await workflow.signIn(guest);
    const card = (name: string) => theirs.getByRole("main").getByText(name, { exact: true });
    const visible = async (fact: string): Promise<string[]> => {
      const models: { name: string }[] = await workflow.read(theirs, "models");
      const names = models.map(({ name }) => name);
      workflow.fact(fact, names);
      return names;
    };
    const seeNothing = async () => {
      await theirs.goto("/");
      await expect(theirs.getByText("No models found", { exact: true })).toBeVisible();
      await expect(card(shared)).toHaveCount(0);
    };

    await workflow.step(theirs, "See nothing before the grant", async () => {
      expect(await visible("models of the guest before the grant")).toEqual([]);
      await seeNothing();
    });

    await workflow.step(page, "Grant View on one collection", () =>
      grantCollection(page, shared, guest.username, "View"),
    );
    await workflow.step(theirs, "See only the granted collection", async () => {
      expect(await visible("models of the guest with the grant")).toEqual([`${shared}-part`]);
      await theirs.goto("/");
      await expect(card(shared).first()).toBeVisible();
      await expect(card(closed)).toHaveCount(0);
    });
    const [{ id }] = await workflow.read(theirs, "models");

    await workflow.step(page, "Withdraw the grant", async () => {
      const access = await openCollectionAccess(page, shared, guest.username);
      const remove = access.getByRole("button", { name: "Remove collection access", exact: true });
      await remove.click();
      await expect(remove).toHaveCount(0);
    });
    await workflow.step(theirs, "See nothing after the withdrawal", async () => {
      const names = await visible("models of the guest after the withdrawal");
      const direct = await theirs.request.get(`/api/v1/models/${id}`);
      workflow.fact("status of a direct read after the withdrawal", direct.status());
      await theirs.goto("/");
      expect(names).toEqual([]);
      expect([403, 404]).toContain(direct.status());
      await seeNothing();
    });
  });
});
