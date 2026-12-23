import type { BrowserContext, Locator, Page, Route } from "@playwright/test";
import { setTimeout as pause } from "node:timers/promises";
import type { Installation } from "../harness/installation.ts";
import { leaf } from "../observer/judge.ts";
import { escaped } from "./names.ts";
import { contentOf, LOOKS, type Step, type Trouble } from "./offers.ts";

const CONTROL_MS = 15_000;
const SLOW_MS = 700;
const CLOSING_MS = 1_500;
const DRAWN_MS = 3_000;
const CHANGES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const OWN_BUSINESS = /^\/api\/v1\/(?:auth|events)\//;
const GCODE = 'input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]';
const MESH = 'input[accept*=".stl"][accept*=".step"]';

const button = (from: Page | Locator, name: string | RegExp) =>
  from.getByRole("button", { name, exact: true });
const tree = (page: Page) => page.getByRole("complementary", { name: "Library", exact: true });
async function rowOf(page: Page, collection: string): Promise<Locator> {
  const shown = tree(page).waitFor({ timeout: DRAWN_MS });
  await shown.catch(() => place(page, "Library").click());
  return tree(page).getByRole("treeitem", { name: collection, exact: true });
}

const card = (page: Page, model: string) =>
  page
    .getByRole("main")
    .getByRole("article")
    .filter({ has: page.getByRole("checkbox", { name: `Select ${model}`, exact: true }) });
const deleted = (page: Page, kind: string, name: string) =>
  page.getByRole("checkbox", { name: `Select deleted ${kind} ${name}`, exact: true }).locator("..");
const details = (page: Page) => page.getByRole("dialog", { name: "Edit Model details" });
const collectionName = (page: Page) =>
  page
    .getByRole("dialog", { name: "New collection", exact: true })
    .getByRole("textbox", { name: "Name", exact: true })
    .or(page.getByRole("textbox", { name: "Collection name", exact: true }));
const title = (page: Page) =>
  page.getByRole("main").getByRole("textbox", { name: "Model name", exact: true });
const overlay = (page: Page) =>
  page.getByRole("dialog").or(page.getByRole("alertdialog")).or(page.getByRole("menu"));
const place = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Navigation" }).getByRole("link", { name, exact: true });

type Press = { press: () => Promise<void>; after?: () => Promise<void> };
const clicking = (target: Locator, twice: boolean): Press => ({
  press: () => (twice ? target.dblclick() : target.click()),
});
const entering = (target: Locator, twice: boolean): Press => ({
  press: async () => {
    await target.press("Enter");
    if (twice) await target.press("Enter", { timeout: 200 }).catch(() => undefined);
  },
});

async function pickCollection(page: Page, held: (string | null)[], to: string | null) {
  const names = held.flatMap((path) => (path === null ? ["None"] : [path, leaf(path)]));
  const now = new RegExp(`^(?:${names.map(escaped).join("|")})$`);
  await button(details(page), now).click();
  const option = to === null ? /^None$/ : new RegExp(`^${escaped(to)} \\(\\d+\\)$`);
  await page
    .getByRole("listbox", { name: "Collections" })
    .getByRole("option", { name: option })
    .click();
}

/** `again` says that the step was tried before, and that it may have taken effect. */
async function prepare(page: Page, step: Step, twice: boolean, again = false): Promise<Press> {
  switch (step.act) {
    case "create-collection":
      await button(page.getByRole("main"), "New collection").first().click();
      await collectionName(page).fill(leaf(step.collection));
      return entering(collectionName(page), twice);
    case "rename-collection":
      await button(page.getByRole("main"), `Rename ${leaf(step.collection)}`).click();
      await collectionName(page).fill(step.to);
      return entering(collectionName(page), twice);
    case "delete-collection": {
      const row = await rowOf(page, step.collection);
      await row.focus();
      await button(row.locator(".."), "Delete collection").click();
      return clicking(button(tree(page), "Delete"), twice);
    }
    case "upload": {
      await button(page, "Upload").first().click();
      for (const { name } of step.files) {
        const mesh = name.endsWith(".stl");
        await page.locator(mesh ? MESH : GCODE).setInputFiles({
          name,
          mimeType: mesh ? "model/stl" : "text/plain",
          buffer: contentOf(name),
        });
      }
      await page
        .getByRole("dialog", { name: "Upload model" })
        .getByLabel("Model name")
        .fill(step.model);
      return clicking(button(page, "Upload to Library"), twice);
    }
    case "rename": {
      await button(page, `Rename ${step.model}`).click();
      await title(page).fill(step.to);
      return entering(title(page), twice);
    }
    case "describe":
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Description" }).fill(step.text);
      return clicking(button(details(page), "Save changes"), twice);
    case "move":
      await button(page, "Edit details").click();
      await pickCollection(page, again ? [step.from, step.to] : [step.from], step.to);
      return clicking(button(details(page), "Save changes"), twice);
    case "tag": {
      await button(
        page,
        new RegExp(`^(?:Add|Edit) tags (?:to|for) ${escaped(step.model)}$`),
      ).click();
      const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
      const search = dialog.getByRole("combobox", { name: "Find or create tag" });
      await search.fill(step.tag);
      const saved = dialog.getByRole("status").filter({ hasText: "Saved" });
      return { ...entering(search, false), after: () => saved.waitFor() };
    }
    case "favorite": {
      const name = step.on
        ? `Add ${step.model} to favorites`
        : `Remove ${step.model} from favorites`;
      return clicking(button(page.getByRole("main"), name), twice);
    }
    case "delete":
      await button(page, "More model actions").click();
      await page.getByRole("menuitem", { name: "Delete model", exact: true }).click();
      return clicking(button(page.getByRole("dialog"), "Delete"), twice);
    case "restore":
    case "restore-collection": {
      const [kind, name] =
        step.act === "restore" ? ["model", step.model] : ["collection", step.collection];
      return clicking(button(deleted(page, kind, name), "Restore"), twice);
    }
    case "purge":
    case "purge-collection": {
      const [kind, name] =
        step.act === "purge" ? ["model", step.model] : ["collection", step.collection];
      await button(deleted(page, kind, name), "Delete").click();
      return clicking(button(page, "Delete forever"), twice);
    }
    case "abandon-edit":
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Description" }).fill("Never saved");
      return clicking(button(details(page), "Cancel"), false);
    default:
      throw new Error(`${step.act} is not a change`);
  }
}

async function pressAgain(page: Page, step: Step): Promise<Press> {
  if (step.act === "create-collection" && (await collectionName(page).isVisible()))
    return entering(collectionName(page), false);
  const send = button(overlay(page), "Upload to Library");
  if (await send.isVisible()) return clicking(send, false);
  const review = button(details(page), "Review latest version");
  if (await review.isVisible()) await review.click();
  await dismiss(page);
  return prepare(page, step, false, true);
}

async function dismiss(page: Page) {
  const open = overlay(page).filter({ visible: true }).or(collectionName(page)).or(title(page));
  for (let tries = 0; tries < 5; tries += 1) {
    const before = await open.count();
    if (!before) return;
    const discard = button(page, /^Discard/);
    if (await discard.isVisible()) await discard.click();
    else if (before === 1 && (await title(page).isVisible())) await title(page).press("Escape");
    else await page.keyboard.press("Escape");
    const deadline = performance.now() + CLOSING_MS;
    while ((await open.count()) >= before && performance.now() < deadline) await pause(50);
  }
}

function trouble(kind: Exclude<Trouble, "double" | "overtaken">) {
  let left = kind === "refused" ? Infinity : 1;
  return async (route: Route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (OWN_BUSINESS.test(pathname)) return route.fallback();
    if (kind === "slow") {
      await pause(SLOW_MS);
      return route.fallback();
    }
    if (!CHANGES.has(request.method()) || left <= 0) return route.fallback();
    left -= 1;
    if (kind === "refused")
      return route.fulfill({ status: 503, json: { detail: "The service is busy. Try later." } });
    if (kind === "answer-lost") await route.fetch();
    return route.abort("connectionreset");
  };
}

const visit = async (context: BrowserContext, open: () => Promise<void>): Promise<Page> => {
  const [opened] = await Promise.all([context.waitForEvent("page"), open()]);
  await opened.waitForLoadState();
  return opened;
};

/**
 * A person at the browser, who works in one tab at a time and does one step after another.
 *
 * `act` does a step, and its trouble lasts until the function it returns is called. It calls
 * `overtake` between opening an edit and saving it, if that is the trouble. `isBehind` says
 * whether another tab or user changed something since this one was last checked, which
 * `fallBehind` says of every tab.
 */
export async function signInUser(context: BrowserContext, { admin }: Installation) {
  if (!admin) throw new Error("The user signs in as the administrator of the installation");
  context.setDefaultTimeout(CONTROL_MS);
  const tabs = [await context.newPage()];
  let at = 0;
  const behind = new Set<Page>();
  const floors = new Map<Page, number>();
  const signIn = async (page: Page) => {
    await page.getByLabel("Username").fill(admin.username);
    await page.getByLabel("Password", { exact: true }).fill(admin.password);
    await button(page, "Sign in").click();
    await button(page, "Upload").first().waitFor();
  };
  const visited = (page: Page) =>
    page.evaluate(() => ({
      index: window.navigation.currentEntry?.index ?? 0,
      count: window.navigation.entries().length,
    }));
  const mark = async (page: Page) => floors.set(page, (await visited(page)).index);

  await tabs[0].goto("/login");
  await signIn(tabs[0]);
  await tabs[0].goto("/");
  await mark(tabs[0]);

  const look = async (page: Page, step: Step): Promise<void> => {
    switch (step.act) {
      case "open-library": {
        const root = button(tree(page).getByRole("tree"), "Library");
        return (await root.isVisible()) ? root.click() : place(page, "Library").click();
      }
      case "open-trash":
        return place(page, "Trash").click();
      case "open-collection": {
        if (!step.collection.includes("/")) return (await rowOf(page, step.collection)).click();
        const folder = new RegExp(`^${escaped(leaf(step.collection))} \\d+ models?$`);
        return button(page.getByRole("main"), folder).click();
      }
      case "open-model":
        await card(page, step.model).hover();
        return card(page, step.model).getByRole("link", { name: "Open full page" }).click();
      case "search":
        await place(page, "Search").click();
        await page
          .getByRole("searchbox")
          .or(page.getByRole("combobox", { name: /^Search/ }))
          .first()
          .fill(step.text);
        return page.keyboard.press("Enter");
      case "find":
        await page.keyboard.press("Control+f");
        await page
          .getByRole("search", { name: "Find in collection" })
          .getByRole("textbox")
          .fill(step.text);
        return page.keyboard.press("Escape");
      case "filter-favorites":
        await button(page.getByRole("main"), /^Filters(?: \d+)?$/)
          .last()
          .click();
        await page
          .getByRole("dialog", { name: "Filter Models" })
          .getByRole("switch", { name: "Favorites" })
          .click();
        return page.keyboard.press("Escape");
      case "clear-filters":
        return button(page.getByRole("main"), "Clear all").click();
      case "back":
        await page.goBack();
        return;
      case "forward":
        await page.goForward();
        return;
      case "reload":
        await page.reload();
        return;
      case "open-tab": {
        const opened = await visit(context, () =>
          page.evaluate(() => void window.open(location.href)),
        );
        await mark(opened);
        at = tabs.push(opened) - 1;
        return;
      }
      case "switch-tab":
        at = (at + 1) % tabs.length;
        return tabs[at].bringToFront();
      case "sign-in-again":
        await button(page, /^My workspace/).click();
        await page.getByRole("menuitem", { name: "Log out", exact: true }).click();
        await signIn(page);
        await mark(page);
        return;
      default:
        return (await prepare(page, step, false)).press();
    }
  };

  const act = async (
    step: Step,
    overtake: () => Promise<void> = async () => undefined,
  ): Promise<() => Promise<void>> => {
    const page = tabs[at];
    if (step.act !== "repeat") await dismiss(page);
    const matches = (url: URL) => url.pathname.startsWith("/api/v1/");
    const handler =
      step.trouble && step.trouble !== "double" && step.trouble !== "overtaken"
        ? trouble(step.trouble)
        : null;
    const end = async () => {
      if (handler) await context.unroute(matches, handler);
    };
    try {
      if (LOOKS.has(step.act)) {
        if (handler) await context.route(matches, handler);
        await look(page, step);
        return end;
      }
      if (handler && step.trouble === "slow") await context.route(matches, handler);
      const twice = step.trouble === "double";
      const { press, after } =
        step.act === "repeat"
          ? await pressAgain(page, step.step)
          : await prepare(page, step, twice);
      if (handler && step.trouble !== "slow") await context.route(matches, handler);
      if (step.trouble === "overtaken") await overtake();
      await press();
      for (const tab of tabs) if (tab !== page) behind.add(tab);
      if (after && step.trouble !== "overtaken" && (!handler || step.trouble === "slow")) {
        await after();
        await dismiss(page);
      }
      return end;
    } catch (error) {
      await end();
      throw error;
    }
  };

  return {
    act,
    page: () => tabs[at],
    address: () => tabs[at].url(),
    reload: async () => {
      await tabs[at].reload();
      behind.delete(tabs[at]);
    },
    tabs: () => tabs.length,
    isBehind: () => behind.has(tabs[at]),
    caughtUp: () => behind.delete(tabs[at]),
    fallBehind: () => tabs.forEach((tab) => behind.add(tab)),
    history: async () => {
      const { index, count } = await visited(tabs[at]);
      return { back: index > (floors.get(tabs[at]) ?? 0), forward: index < count - 1 };
    },
  };
}

export type User = Awaited<ReturnType<typeof signInUser>>;
