/** A correct Library must pass the observer after every action, or no explorer can trust it. */
import { test as base, expect, type Locator, type Page, type Response } from "@playwright/test";
import { settleLibraryRead } from "../../e2e/_library";
import { resume, start, stop, type Installation } from "../harness/installation";
import { finish, session } from "../harness/journey";
import { openSendDialog } from "../library-inspector";
import {
  clickModelAction,
  gcodeFor,
  libraryTool,
  modelCard,
  openModelPage,
  uploadModel,
} from "../util";
import { sha256 } from "./api";
import { observeInstallation } from "./installation-views";
import type { Observer } from "./observer";
import type { Action, Artifact, Details, Intent, Outcome } from "./world";

const test = base.extend<{ installation: Installation }>({
  baseURL: async ({ installation }, provide) => provide(installation.origin),
  installation: async ({ browserName }, provide, info) => {
    const home = info.outputPath(`installation-${browserName}`);
    try {
      await provide(await start(home));
    } finally {
      await finish(home, info);
    }
  },
});

const gcode = (name: string): Artifact => ({
  name: `${name}.gcode`,
  sha256: sha256(Buffer.from(gcodeFor(name))),
});
const details = (name: string, collection: string | null = null): Details => ({
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
});

async function loseNextAnswer(
  page: Page,
  method: string,
  path: RegExp,
): Promise<() => Promise<void>> {
  const lost = Promise.withResolvers<void>();
  let left = 1;
  const matches = (url: URL) => path.test(url.pathname);
  await page.route(matches, async (route) => {
    if (route.request().method() !== method || !left) return route.fallback();
    left -= 1;
    await route.fetch();
    await route.abort("connectionreset");
    lost.resolve();
  });
  return () => lost.promise;
}

async function signIn(page: Page, { admin }: Installation) {
  if (!admin) throw new Error("Missing administrator");
  await page.goto("/login");
  await page.getByLabel("Username").fill(admin.username);
  await page.getByLabel("Password", { exact: true }).fill(admin.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page
    .getByRole("navigation", { name: "Navigation", exact: true })
    .getByRole("link", { name: "Library", exact: true })
    .click();
  await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
}

const tree = (page: Page) => page.getByRole("complementary", { name: "Library", exact: true });
const inTrash = (page: Page, kind: string, name: string) =>
  page.getByRole("checkbox", { name: `Select deleted ${kind} ${name}`, exact: true }).locator("..");

async function nameCollection(page: Page, name: string) {
  await libraryTool(page, "New collection").first().click();
  const input = page
    .getByRole("dialog", { name: "New collection", exact: true })
    .getByRole("textbox", { name: "Name", exact: true })
    .or(page.getByRole("textbox", { name: "Collection name", exact: true }));
  await input.fill(name);
  await input.press("Enter");
  return input;
}

async function deleteCollection(page: Page, name: string) {
  const row = tree(page).getByRole("treeitem", { name, exact: true });
  await row.focus();
  await row.locator("..").getByRole("button", { name: "Delete collection", exact: true }).click();
  await tree(page).getByRole("button", { name: "Delete", exact: true }).click();
  await expect(row).toHaveCount(0);
}

async function describe(page: Page, text: string) {
  await clickModelAction(page, "Edit details");
  const dialog = page.getByRole("dialog", { name: "Edit Model details" });
  await dialog.getByRole("textbox", { name: "Description" }).fill(text);
  await dialog.getByRole("button", { name: "Save changes", exact: true }).click();
  return dialog;
}

type Drive = () => Promise<void | Locator | Response | null>;

const median = (values: number[]) =>
  values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0;

class Journey {
  readonly times: number[] = [];
  readonly own: number[] = [];
  readonly performed = new Set<string>();
  readonly #observer: Observer;
  constructor(observer: Observer) {
    this.#observer = observer;
  }
  async step(name: string, note: () => Action, drive: Drive): Promise<Action> {
    return test.step(name, async () => {
      await drive();
      const action = note();
      const verdict = await this.#observer.check();
      const { ms, workMs } = verdict;
      const judged = expect.any(Array);
      expect.soft(verdict, name).toEqual({ verdict: "agrees", judged, ms, workMs });
      this.times.push(ms);
      this.own.push(ms - workMs);
      this.performed.add(name);
      return action;
    });
  }
  act(name: string, intent: Intent, drive: Drive, outcome: Outcome = "done") {
    return this.step(name, () => this.#observer.record(intent, outcome), drive);
  }
  again(name: string, action: Action, drive: Drive, outcome: Outcome = "done") {
    return this.step(name, () => this.#observer.retry(action, outcome), drive);
  }
}

test.describe("observer of a real installation", () => {
  test("agrees with every action of a Library journey", async ({ installation, page }, info) => {
    const { emulator, admin } = installation;
    if (!admin) throw new Error("Missing administrator");
    const owner = await session(installation, admin);
    await owner.send("printers", { name: "Bench", moonraker_url: emulator });
    await signIn(page, installation);
    const observer = await observeInstallation(installation, page, { timeoutMs: 90_000 });
    const journey = new Journey(observer);
    const look: Intent = { do: "look" };
    const trash = () => page.goto("/settings?section=trash");
    const collection = (name: string) =>
      tree(page).getByRole("treeitem", { name, exact: true }).click();
    const heading = (name: string) => page.getByRole("heading", { name, exact: true, level: 1 });

    await journey.act("open the Library", look, () => page.goto("/?type=all"));
    await journey.act("hide Models in the sidebar", look, () =>
      page.getByRole("button", { name: "Hide models in tree", exact: true }).click(),
    );
    await journey.act("create a collection", { do: "create-collection", collection: "parts" }, () =>
      nameCollection(page, "parts"),
    );
    await journey.act(
      "be refused a second collection of the same name",
      { do: "create-collection", collection: "parts" },
      () => nameCollection(page, "parts"),
      "refused",
    );
    await page.keyboard.press("Escape");
    await journey.act(
      "upload a Model",
      { do: "add-model", details: details("gear", "parts"), files: [gcode("gear")] },
      () => uploadModel(page, "gear", { collection: "parts" }),
    );
    await journey.act(
      "upload a Model outside collections",
      { do: "add-model", details: details("bracket"), files: [gcode("bracket")] },
      () => uploadModel(page, "bracket"),
    );
    await journey.act(
      "upload the same file again",
      { do: "add-model", details: details("copy"), files: [gcode("bracket")] },
      async () => {
        const form = new FormData();
        form.set("file", new Blob([gcodeFor("bracket")]), "bracket.gcode");
        form.set("model_name", "copy");
        await owner.finished(await owner.send("ingest/orca", form));
      },
    );
    await journey.act("open a Model", look, () => openModelPage(page, "bracket"));
    await journey.act(
      "rename a Model",
      { do: "edit", models: ["bracket"], set: { name: "wall bracket" } },
      async () => {
        await page.getByRole("button", { name: "Rename bracket", exact: true }).click();
        const title = page.getByRole("textbox", { name: "Model name", exact: true });
        await title.fill("wall bracket");
        await title.press("Enter");
        await expect(heading("wall bracket")).toBeVisible();
      },
    );
    await journey.act(
      "describe a Model",
      { do: "edit", models: ["wall bracket"], set: { description: "Print two" } },
      async () => expect(await describe(page, "Print two")).toBeHidden(),
    );
    await journey.act(
      "tag a Model",
      { do: "edit", models: ["wall bracket"], set: { tags: ["petg"] } },
      async () => {
        await page.getByRole("button", { name: "Add tags to wall bracket" }).click();
        const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
        const search = dialog.getByRole("combobox", { name: "Find or create tag" });
        await search.fill("petg");
        await search.press("Enter");
        await expect(dialog.getByRole("status")).toHaveText("Saved");
        await search.press("Escape");
        await expect(dialog).toBeHidden();
      },
    );
    await journey.act(
      "mark a favorite",
      { do: "edit", models: ["wall bracket"], set: { favorite: true } },
      async () => {
        await page.getByRole("button", { name: "Add wall bracket to favorites" }).click();
        await expect(
          page.getByRole("button", { name: "Remove wall bracket from favorites" }),
        ).toBeVisible();
      },
    );
    await journey.act("cancel an edit", look, async () => {
      await clickModelAction(page, "Edit details");
      const dialog = page.getByRole("dialog", { name: "Edit Model details" });
      await dialog.getByRole("textbox", { name: "Description" }).fill("Discarded");
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toBeHidden();
    });
    await journey.act(
      "add a Revision",
      { do: "add-file", model: "wall bracket", file: gcode("stronger") },
      async () => {
        await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
        await page.getByRole("button", { name: "Add revision", exact: true }).click();
        const dialog = page.getByRole("dialog");
        await page.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
          name: "stronger.gcode",
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor("stronger")),
        });
        await dialog.getByRole("button", { name: "Add revision", exact: true }).click();
        await expect(page.getByText("Rev 2", { exact: true }).first()).toBeVisible();
      },
    );
    const answered = await loseNextAnswer(page, "PATCH", /^\/api\/v1\/models\/\d+$/);
    const edit = await journey.act(
      "lose the answer to an edit",
      { do: "edit", models: ["wall bracket"], set: { description: "Print four" } },
      async () => {
        await page.getByRole("tab", { name: "Overview", exact: true }).click();
        await describe(page, "Print four");
        await answered();
      },
      "lost",
    );
    await journey.again("repeat the edit", edit, async () => {
      await page.reload();
      await expect(await describe(page, "Print four")).toBeHidden();
    });
    await journey.act("delete a Model", { do: "delete", models: ["wall bracket"] }, async () => {
      await clickModelAction(page, "Delete model");
      await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
      await expect(modelCard(page, "wall bracket")).toHaveCount(0);
    });
    await journey.act("open Trash", look, trash);
    await journey.act("restore a Model", { do: "restore", models: ["wall bracket"] }, async () => {
      const row = inTrash(page, "model", "wall bracket");
      await row.getByRole("button", { name: "Restore", exact: true }).click();
      await expect(row).toHaveCount(0);
    });
    await journey.act("go back to the Library", look, async () => {
      await page.goto("/?type=all");
      await settleLibraryRead(page, modelCard(page, "wall bracket"));
    });
    await journey.act("cancel a print", look, async () => {
      await modelCard(page, "wall bracket").click();
      const dialog = await openSendDialog(page);
      await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
      await expect(dialog).toHaveCount(0);
    });
    await journey.act(
      "send a file to the printer",
      { do: "print", order: { sha256: gcode("bracket").sha256, start: false } },
      async () => {
        const dialog = await openSendDialog(page);
        await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
        await expect(dialog).toHaveCount(0);
      },
    );
    await journey.act(
      "start a print",
      { do: "print", order: { sha256: gcode("bracket").sha256, start: true } },
      async () => {
        const dialog = await openSendDialog(page);
        await dialog.getByRole("checkbox", { name: "Start print immediately" }).check();
        await dialog.getByRole("button", { name: "Send & start print", exact: true }).click();
        await expect(dialog).toHaveCount(0);
      },
    );
    await journey.act("open a collection", look, () => collection("parts"));
    await journey.act(
      "rename a collection",
      { do: "rename-collection", collection: "parts", to: "spares" },
      async () => {
        await page
          .getByRole("main")
          .getByRole("button", { name: "Rename parts", exact: true })
          .click();
        const input = page.getByRole("textbox", { name: "Collection name", exact: true });
        await input.fill("spares");
        await input.press("Enter");
        await expect(heading("spares")).toBeVisible();
      },
    );
    await journey.act("reload the page", look, () => page.reload());
    await journey.act("go back in history", look, () => page.goBack());
    await journey.act(
      "delete a collection with its Models",
      { do: "delete-collection", collection: "spares" },
      () => deleteCollection(page, "spares"),
    );
    await journey.act(
      "restore a collection",
      { do: "restore-collection", collection: "spares" },
      async () => {
        await trash();
        const row = inTrash(page, "collection", "spares");
        await row.getByRole("button", { name: "Restore", exact: true }).click();
        await expect(row).toHaveCount(0);
      },
    );
    await journey.act("purge a Model", { do: "purge", models: ["gear"] }, async () => {
      const row = inTrash(page, "model", "gear");
      await row.getByRole("button", { name: "Delete", exact: true }).click();
      await page.getByRole("button", { name: "Delete forever" }).click();
      await expect(row).toHaveCount(0);
    });
    await observer.close();
    const [total, own] = [journey.times, journey.own].map((times) => Math.round(median(times)));
    info.annotations.push({
      type: "observer",
      description: `${journey.performed.size} actions, median check ${total} ms, ${own} ms without the installation's work`,
    });
    expect(journey.performed.size).toBe(journey.times.length);
  });

  test("names what changed behind the user's back", async ({ installation, page }) => {
    const { admin, api, emulator, home } = installation;
    if (!admin) throw new Error("Missing administrator");
    const owner = await session(installation, admin);
    await owner.finished(await owner.upload("clip", "orca"));
    await signIn(page, installation);
    await page.goto("/?type=all");
    await settleLibraryRead(page, modelCard(page, "clip"));
    const observer = await observeInstallation(installation, page, { patienceMs: 1_000 });
    const found = async () => {
      const verdict = await observer.check();
      if (verdict.verdict !== "disagrees") return verdict;
      return verdict.discrepancies.map(
        ({ kind, subject }) => `${kind}: ${subject.split(" at ")[0]}`,
      );
    };

    await test.step("a wrong card", async () => {
      const title = modelCard(page, "clip").getByRole("heading", { name: "clip" });
      const choice = page.getByRole("checkbox", { name: "Select clip", exact: true });
      await expect(title).toBeVisible();
      await choice.evaluate((box) => box.setAttribute("aria-label", "Select cap"));
      expect(await found()).toEqual(["page-disagrees: cards"]);
      await page.reload();
      expect(await found()).toMatchObject({ verdict: "agrees" });
    });
    await test.step("a print nobody confirmed", async () => {
      await fetch(`${emulator}/printer/print/start?filename=existing.gcode`, { method: "POST" });
      expect(await found()).toEqual(["command-extra: start"]);
    });
    await test.step("a Model nobody uploaded", async () => {
      await owner.finished(await owner.upload("stranger", "orca"));
      await expect(modelCard(page, "stranger")).toBeVisible({ timeout: 30_000 });
      expect(await found()).toEqual(["unexpected: Model stranger"]);
    });
    await test.step("a deletion nobody asked for", async () => {
      const login = await page.request.post(`${api}/api/v1/auth/login`, { data: admin });
      const { access_token: token } = await login.json();
      const headers = { Authorization: `Bearer ${token}` };
      const models: { id: number; name: string }[] = await (
        await fetch(`${api}/api/v1/models`, { headers })
      ).json();
      const clip = models.find(({ name }) => name === "clip");
      await fetch(`${api}/api/v1/models/${clip?.id}`, { method: "DELETE", headers });
      expect(await found()).toContain("missing: Model clip");
    });
    await test.step("a service that is gone", async () => {
      await stop(home, ["backend"]);
      expect(await found()).toMatchObject({ verdict: "inconclusive", reason: "unreachable" });
      await resume(home, ["backend"]);
    });
    await test.step("a browser that is gone", async () => {
      await page.close();
      expect(await found()).toMatchObject({ verdict: "inconclusive", reason: "browser-lost" });
    });
  });
});
