/** The network or the server goes away and returns under an open page. */
import { resume, stop } from "../harness/installation";
import { expect, test } from "./fixtures";
import {
  draftDescription,
  draftQueueJob,
  followConnections,
  openModel,
  recordWrites,
  save,
  signIn,
} from "./steps";

const RECONNECTION_MS = 45_000;

test.describe.configure({ timeout: 120_000 });

test.describe("a page whose connection was lost", () => {
  for (const { lost, service, degrees } of [
    { lost: "network", service: "web", degrees: 180 },
    { lost: "server", service: "backend", degrees: 190 },
  ] as const)
    test(`an open printer follows the machine again after the ${lost} returns`, async ({
      administrator,
      installation,
      page,
    }) => {
      const member = await administrator.member("operator");
      const printer = await administrator.printer();
      await administrator.allowPrinter(printer, member, "control");
      await signIn(page, member);
      await page.goto(`/printers/${printer.id}`);
      await expect(page.getByText("Moonraker · Live")).toBeVisible();
      const writes = recordWrites(page);
      let loads = 0;
      page.on("load", () => (loads += 1));

      await stop(installation.home, [service]);
      await expect(page.getByText("Moonraker · Reconnecting…")).toBeVisible();
      await administrator.heat(degrees);
      const commands = administrator.printerCommands();
      await resume(installation.home, [service]);

      await expect(page.getByText("Moonraker · Live")).toBeVisible({ timeout: RECONNECTION_MS });
      await expect(page.getByText(`${degrees} °C`).first()).toBeVisible();
      expect(loads).toBe(0);
      expect(writes.filter((write) => !write.endsWith("ticket"))).toEqual([]);
      expect(administrator.printerCommands()).toEqual(commands);
    });

  test(
    "a save without a network is not repeated when it returns",
    { tag: "@pr-smoke" },
    async ({ administrator, installation, page }) => {
      const member = await administrator.member("member");
      const collection = await administrator.collection("shared");
      await administrator.allowCollection(collection, member, "edit");
      const model = await administrator.model(collection);
      const renamed = administrator.name("renamed");
      const draft = "Written on the train";
      await signIn(page, member);
      const connections = followConnections(page, "/api/v1/events/ws");
      await openModel(page, model);
      await expect.poll(() => connections.opened).toBeGreaterThan(0);
      const editor = await draftDescription(page, draft);
      const writes = recordWrites(page);
      const saves = () => writes.filter((write) => write.startsWith("PATCH"));

      await stop(installation.home, ["web"]);
      await save(editor);
      await expect(editor.getByRole("alert")).toContainText("The save was not confirmed.");
      await administrator.renameModel(model.id, renamed);
      await resume(installation.home, ["web"]);

      await expect(
        page.getByRole("heading", { name: renamed, exact: true, includeHidden: true }),
      ).toBeVisible({
        timeout: RECONNECTION_MS,
      });
      await expect(editor.getByRole("textbox", { name: "Description", exact: true })).toHaveValue(
        draft,
      );
      expect(saves()).toHaveLength(1);
      expect((await administrator.readModel(model.id)).description).toBeNull();

      await editor.getByRole("button", { name: "Review latest version" }).click();
      await page
        .getByRole("dialog")
        .getByRole("button", { name: /draft again|retry/i })
        .click();
      await expect(page.getByText("Model updated")).toBeVisible();
      expect(await administrator.readModel(model.id)).toMatchObject({
        name: renamed,
        description: draft,
      });
      expect(saves()).toHaveLength(2);
    },
  );

  test("a queued print whose answer was lost is not queued twice", async ({
    administrator,
    page,
  }) => {
    const member = await administrator.member("member");
    const collection = await administrator.collection("shared");
    await administrator.allowCollection(collection, member, "edit");
    const model = await administrator.model(collection);
    const printer = await administrator.printer();
    await administrator.allowPrinter(printer, member, "print");
    await signIn(page, member);
    const dialog = await draftQueueJob(page, printer, model);
    const add = dialog.getByRole("button", { name: "Add to queue" });
    await page.route(
      "**/api/v1/fleet/queue",
      async (route) => {
        const response = await route.fetch();
        expect(response.status()).toBe(201);
        await route.abort("connectionreset");
      },
      { times: 1 },
    );
    await add.click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    expect(await administrator.queuedBy(member)).toHaveLength(1);

    await add.click();
    await expect(page.getByText("Added to fleet queue")).toBeVisible();
    expect(await administrator.queuedBy(member)).toHaveLength(1);
  });
});
