import type { BrowserContext, Page } from "@playwright/test";
import { setTimeout as pause } from "node:timers/promises";
import type { Installation } from "../harness/installation.ts";
import { connect } from "./api.ts";
import type { Member } from "./session.ts";
import { watchBrowser } from "./browser.ts";
import type { Shown } from "./judge.ts";
import { createObserver, Unread, type Limits, type Views } from "./observer.ts";
import { factsOf } from "./page-facts.ts";
import { connectPrinter } from "./printer.ts";
import { readFinished, readWorkshop, withDigests, withFilament } from "./workshop-api.ts";

const POLL_MS = 10;
const PAGE_TIMEOUT_MS = 20_000;

/**
 * Read the four views of an installation of the harness, through the tab its user works in.
 *
 * With registered printers, what each of them received belongs to the workshop in `stored`.
 */
export async function installationViews(
  installation: Installation,
  current: () => Page,
  people: Member[] = [],
): Promise<{ views: Views; close: () => Promise<void> }> {
  const { admin, api } = installation;
  if (!admin) throw new Error("The observer needs the administrator of the installation");
  const context: BrowserContext = current().context();
  const [{ stored: library, work, derived, secrets, json }, printer] = await Promise.all([
    connect(api, admin, { people }),
    connectPrinter(installation),
  ]);
  const workshop = () => readWorkshop(json, installation.emulator);
  const isWorkshop = (await workshop()).machines.length > 0;
  const stored = async (quick = false) => {
    const [held, printing] = await Promise.all([
      library(quick),
      isWorkshop ? workshop() : undefined,
    ]);
    if (!printing) return { ...held, finished: await readFinished(json) };
    const named = withDigests(printing, held.models);
    return { ...held, workshop: quick ? named : await withFilament(named, held.models, json) };
  };
  const browser = await watchBrowser(context, secrets);
  let copy: { page: Page | null; opened: Promise<Page> } | null = null;
  let crashed = false;
  const watchCrash = (page: Page) => page.on("crash", () => (crashed = true));
  context.pages().forEach(watchCrash);
  context.on("page", watchCrash);

  const unread = (error: Error): never => {
    throw new Unread(error.message);
  };
  const read = async (from: Page): Promise<Shown> => {
    const snapshot = await from
      .locator("body")
      .ariaSnapshot({ timeout: PAGE_TIMEOUT_MS })
      .catch(unread);
    const { pathname, search } = new URL(from.url());
    return factsOf(pathname + search, snapshot);
  };
  const open = async () => {
    const [opened] = await Promise.all([
      context.waitForEvent("page", { timeout: PAGE_TIMEOUT_MS }),
      current().evaluate(() => {
        window.open(location.href);
      }),
    ]);
    await opened.waitForLoadState("load", { timeout: PAGE_TIMEOUT_MS });
    return opened;
  };
  const views: Views = {
    stored,
    printing: async (models) => withDigests(await workshop(), models),
    work,
    derived,
    printed: isWorkshop ? async () => ({ commands: [], files: [] }) : printer.read,
    shown: () => read(current()),
    reloaded: async () => {
      copy ??= { page: null, opened: open() };
      const visit = copy;
      const reloaded = await visit.opened.catch(unread);
      visit.page = reloaded;
      const deadline = performance.now() + PAGE_TIMEOUT_MS;
      while (browser.flying(reloaded) && performance.now() < deadline) await pause(POLL_MS);
      return read(reloaded);
    },
    evidence: browser.evidence,
    said: browser.said,
    waiting: () => {
      const waited = browser.flying(current()) + (copy?.page ? browser.flying(copy.page) : 0);
      return waited ? `${waited} requests of the page` : null;
    },
    activity: browser.started,
    unended: (since) => browser.unended(current(), since),
    endCheck: async (judged) => {
      if (judged) {
        browser.forget(judged.problems);
        await printer.forget(judged.printed);
      }
      const visit = copy;
      copy = null;
      const opened = await visit?.opened.catch(() => null);
      await opened?.close();
    },
    lost: () => crashed || current().isClosed() || !context.browser()?.isConnected(),
  };
  const close = async () => {
    browser.close();
    await views.endCheck(null);
  };
  return { views, close };
}

/** Observe an installation of the harness through the page its user works in. */
export async function observeInstallation(
  installation: Installation,
  page: Page,
  limits: Partial<Limits> = {},
) {
  return observeTabs(installation, () => page, limits);
}

/**
 * Observe an installation whose user changes tabs. `current` is the tab they work in now, and
 * `people` are those without the rights of an administrator who are observed too.
 */
export async function observeTabs(
  installation: Installation,
  current: () => Page,
  { people, ...limits }: Partial<Limits> & { people?: Member[] } = {},
) {
  const { views, close } = await installationViews(installation, current, people);
  return { ...(await createObserver(views, limits)), close };
}
