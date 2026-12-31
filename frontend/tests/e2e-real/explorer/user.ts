import type { BrowserContext, Page, Route } from "@playwright/test";
import { setTimeout as pause } from "node:timers/promises";
import type { Bench } from "../harness/bench.ts";
import type { Installation } from "../harness/installation.ts";
import type { Member } from "../observer/session.ts";
import type { Press, Seat, Trouble } from "./act.ts";
import { button, overlay, pressIfPossible } from "./controls.ts";
import { actOf, DOMAINS, type Bare, type Step } from "./domains.ts";
import { doneBy, outcomeOf } from "./offers.ts";

const CONTROL_MS = 15_000;
const SLOW_MS = 700;
const CLOSING_MS = 1_500;
const CHANGES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const TOO_MANY_MS = 5_000;
const OWN_BUSINESS = /^\/api\/v1\/(?:auth|events)\//;

const change = (step: Bare) => {
  const act = actOf(step);
  if (act.does === "look") throw new Error(`${step.act} is not a change`);
  return act;
};

async function pressAgain(page: Page, step: Bare): Promise<Press> {
  const act = change(step);
  const open = await act.repeat?.(page);
  if (open) return open;
  await dismiss(page);
  return act.prepare(page, step, { twice: false, again: true, bench: null });
}

async function dismiss(page: Page) {
  const drafts = DOMAINS.flatMap((domain) => domain.drafts(page));
  const open = drafts.reduce(
    (all, draft) => all.or(draft),
    overlay(page).filter({ visible: true }),
  );
  const pressEscape = async () => {
    for (const draft of drafts) if (await draft.isVisible()) return draft.press("Escape");
    return page.keyboard.press("Escape");
  };
  for (let tries = 0; tries < 5; tries += 1) {
    const before = await open.count();
    if (!before) return;
    const discard = button(page, /^Discard/);
    const cancel = button(open, "Cancel").last();
    if (await discard.isVisible()) await discard.click();
    else if (tries > 0 && (await cancel.isVisible())) await cancel.click();
    else if (before === 1) await pressEscape();
    else await page.keyboard.press("Escape");
    const deadline = performance.now() + CLOSING_MS;
    while ((await open.count()) >= before && performance.now() < deadline) await pause(50);
  }
}

async function putAway(page: Page) {
  for (const domain of DOMAINS) await domain.putAway(page);
}

const ASKS = /\/(?:fleet\/compatibility|ws-ticket)$/;

type ByRoute = Exclude<Trouble, "double" | "overtaken" | "barred">;
const isByRoute = (kind: Trouble | undefined): kind is ByRoute =>
  kind !== undefined && !["double", "overtaken", "barred"].includes(kind);

function trouble(kind: ByRoute) {
  let left = kind === "refused" ? Infinity : 1;
  return async (route: Route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (OWN_BUSINESS.test(pathname)) return route.fallback();
    if (kind === "slow") {
      await pause(SLOW_MS);
      return route.fallback();
    }
    if (!CHANGES.has(request.method()) || ASKS.test(pathname) || left <= 0) return route.fallback();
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
 * `overtake` between opening an edit and saving it, if a colleague is the trouble, and throws
 * `Prevented` if the page then no longer lets them save. `isBehind` says
 * whether another tab or user changed something since this one was last checked, which
 * `fallBehind` says of every tab. The administrator works first, and `people` may take their place.
 *
 * What a change that may have failed keeps on the page, such as a selection, is put away before
 * the next step. After one that was done it is the product's fault, and stays in the way.
 */
export async function signInUser(
  context: BrowserContext,
  { admin }: Installation,
  { people = [], bench = null }: { people?: Member[]; bench?: Bench | null } = {},
) {
  if (!admin) throw new Error("The user signs in as the administrator of the installation");
  context.setDefaultTimeout(CONTROL_MS);
  const tabs = [await context.newPage()];
  let at = 0;
  const behind = new Set<Page>();
  const unsure = new Set<Page>();
  const failed = new Set<Page>();
  const floors = new Map<Page, number>();
  let current: { username: string; password: string } = admin;
  const signIn = async (page: Page) => {
    await page.getByLabel("Username").fill(current.username);
    await page.getByLabel("Password", { exact: true }).fill(current.password);
    for (;;) {
      const [answer] = await Promise.all([
        page.waitForResponse((one) => new URL(one.url()).pathname === "/api/v1/auth/login"),
        button(page, "Sign in").click(),
      ]);
      if (answer.status() !== 429) break;
      await pause(TOO_MANY_MS);
    }
    await page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("link", { name: "Library", exact: true })
      .click();
    await button(page, "Upload").first().waitFor();
  };
  const signOut = async (page: Page) => {
    await button(page, /^My workspace/).click();
    await page.getByRole("menuitem", { name: "Log out", exact: true }).click();
  };
  const visited = (page: Page) =>
    page.evaluate(() => ({
      index: window.navigation.currentEntry?.index ?? 0,
      count: window.navigation.entries().length,
    }));
  const mark = async (page: Page) => floors.set(page, (await visited(page)).index);

  await tabs[0].goto("/login");
  await signIn(tabs[0]);
  await tabs[0].goto("/?type=all");
  await mark(tabs[0]);

  const seat: Seat = {
    openTab: async () => {
      const opened = await visit(context, () =>
        tabs[at].evaluate(() => void window.open(location.href)),
      );
      await mark(opened);
      at = tabs.push(opened) - 1;
    },
    switchTab: () => {
      at = (at + 1) % tabs.length;
      return tabs[at].bringToFront();
    },
    signInAgain: async () => {
      const page = tabs[at];
      await signOut(page);
      await signIn(page);
      await mark(page);
    },
    comeIn: async (person) => {
      const page = tabs[at];
      const next = person === null ? admin : people.find(({ username }) => username === person);
      if (!next) throw new Error(`${person} has no account`);
      await signOut(page);
      current = next;
      await signIn(page);
      await mark(page);
    },
  };

  let withheld = false;
  const noteOutcome = (page: Page, step: Step) => {
    const outcome = outcomeOf(step);
    if (outcome === "lost") unsure.add(page);
    if (outcome !== "done" || unsure.has(page) || behind.has(page)) failed.add(page);
    else failed.delete(page);
  };

  const act = async (
    step: Step,
    overtake: () => Promise<void> = async () => undefined,
  ): Promise<() => Promise<void>> => {
    const page = tabs[at];
    if (step.act !== "repeat") {
      await dismiss(page);
      if (failed.has(page)) await putAway(page);
    }
    noteOutcome(page, step);
    withheld = false;
    const matches = (url: URL) => url.pathname.startsWith("/api/v1/");
    const handler = isByRoute(step.trouble) ? trouble(step.trouble) : null;
    const isOvertaken = step.trouble === "overtaken" || step.trouble === "barred";
    const end = async () => {
      if (handler) await context.unroute(matches, handler);
    };
    try {
      const act = actOf(doneBy(step));
      if (act.does === "look") {
        if (handler) await context.route(matches, handler);
        await act.look(page, doneBy(step), seat);
        return end;
      }
      if (handler && step.trouble === "slow") await context.route(matches, handler);
      const twice = step.trouble === "double";
      const pressing =
        step.act === "repeat"
          ? await pressAgain(page, step.step)
          : await act.prepare(page, doneBy(step), { twice, again: false, bench });
      if (handler && step.trouble !== "slow") await context.route(matches, handler);
      if (isOvertaken) await overtake();
      if (step.trouble === "barred") await pressIfPossible(page, pressing, CONTROL_MS);
      else await pressing.press();
      withheld = pressing.isWithheld ?? false;
      if (withheld) failed.add(page);
      for (const tab of tabs) if (tab !== page) behind.add(tab);
      const { after } = pressing;
      if (after && !isOvertaken && (!handler || step.trouble === "slow")) {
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
      for (const about of [behind, unsure, failed]) about.delete(tabs[at]);
    },
    tabs: () => tabs.length,
    isBehind: () => behind.has(tabs[at]),
    wasWithheld: () => withheld,
    caughtUp: () => behind.delete(tabs[at]),
    fallBehind: () => tabs.forEach((tab) => behind.add(tab)),
    history: async () => {
      const { index, count } = await visited(tabs[at]);
      return { back: index > (floors.get(tabs[at]) ?? 0), forward: index < count - 1 };
    },
  };
}

export type User = Awaited<ReturnType<typeof signInUser>>;
