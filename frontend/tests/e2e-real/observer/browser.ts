import type { BrowserContext, Page, Request, Response } from "@playwright/test";
import type { Problem } from "./judge.ts";
import { redact } from "./redact.ts";

const STREAMS = new Set(["eventsource", "websocket", "media", "ping"]);
const MAX_TEXT = 400;
const LIST = "/api/v1/models/browse";
const LOOKUP = "/api/v1/collections/lookup";
const CHILDREN = "/api/v1/collections/children";
const ENDLESS = 120;
const TIMED = 40;
const OLD_MS = 10_000;
const CHANGES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const FILE = /^(?:POST|PUT) \S*\/(?:chunks\/\d+|gcode-revisions|images|cover|upload|ingest\/\w+)$/;
const ERROR_CODE = /^[a-z][a-z0-9_]*$/;

declare global {
  interface Window {
    reportNoticeToObserver?: (text: string) => void;
    observedDocument?: Document;
  }
}

function reportNotices() {
  const selector =
    '[role="alert"], [aria-live="assertive"], [aria-invalid="true"], [data-sonner-toast]:is([data-type="error"], [data-type="warning"])';
  const told = new WeakMap<Element, string>();
  const report = window.reportNoticeToObserver;
  if (!report || window.observedDocument === document) return;
  window.observedDocument = document;
  const scan = () => {
    for (const element of document.querySelectorAll(selector)) {
      const field = element.getAttribute("aria-invalid") === "true";
      const label = element.getAttribute("aria-label") ?? element.id;
      const text = field ? `invalid field ${label}` : (element.textContent ?? "").trim();
      if (!text || told.get(element) === text) continue;
      told.set(element, text);
      report(text);
    }
  };
  new MutationObserver(scan).observe(document, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: ["role", "aria-invalid", "aria-live", "data-type"],
  });
  scan();
}

type Flight = { page: Page | null; notices: number; begun: number; at: number };
type Watched = { problem: Problem; request: string | null; flight: Flight | null };

const hasLeftLibrary = (page: Page) => page.isClosed() || new URL(page.url()).pathname !== "/";

export type Evidence = { problems: Problem[]; notices: string[] };

/** What a page waits for. `request` tells one request from another, and is null for a loop. */
export type Unended = { found: string; request: number | null };

/**
 * Record what goes wrong in every page of a browser context, without credentials.
 *
 * It keeps methods, addresses without their query values, status codes and messages, and which
 * collection a failed look-up asked for. It never reads headers or cookies, and of all bodies
 * only the error code of an answer 409. A request that the page cancelled itself is not
 * a failure, and one that succeeds later is marked as recovered.
 *
 * `said` tells in order, for somebody who reads a report, every notice, every change that was asked
 * for and every answer with an error. Nothing is judged by it, and nothing is forgotten.
 *
 * `unended` is what a page still waits for: requests that it goes on making, or one that has had
 * no answer for `oldMs`. The fastest timer of the product asks 40 times in the time of a check. A
 * page is in a loop if it asks for some addresses more often than that, and for these together
 * three times as often. A slow machine makes fewer requests, not more. A file that is being sent
 * may take any time, so nothing is said of it.
 *
 * A tab opened by a page keeps its window and changes its document after the init script ran,
 * so it is asked for notices again once it has loaded.
 */
export async function watchBrowser(
  context: BrowserContext,
  secrets: readonly string[] = [],
  { oldMs } = { oldMs: OLD_MS },
) {
  const flying = new Map<Request, Flight>();
  const problems: Watched[] = [];
  const lists = new Map<Page | null, number>();
  const notices: string[] = [];
  const begun: { page: Page | null; address: string }[] = [];
  const said: string[] = [];
  let started = 0;
  const clean = (text: string) => redact(text, secrets).slice(0, MAX_TEXT);
  const pageOf = (request: Request) => {
    try {
      return request.frame().page();
    } catch {
      return null;
    }
  };
  const addressOf = (request: Request) =>
    clean(`${request.method()} ${new URL(request.url()).pathname}`);
  const keyOf = (request: Request) => `${request.method()} ${request.url()}`;
  const lookupOf = ({ pathname, searchParams }: URL) => {
    const parent = searchParams.get("parent_id");
    if (pathname === CHILDREN && parent !== null) return `collections/${parent}`;
    if (pathname !== LOOKUP) return null;
    const [id, path] = [searchParams.get("id"), searchParams.get("path")];
    const asked = id === null ? `?c=${path}` : `collections/${id}`;
    return secrets.some((secret) => secret && asked.includes(secret)) ? null : asked;
  };
  const failed = (request: Request, flight: Flight, reason: string, code: string | null = null) => {
    const url = new URL(request.url());
    problems.push({
      problem: {
        kind: "request",
        method: request.method(),
        address: clean(url.pathname + url.search),
        reason: clean(reason),
        code: code && clean(code),
        lookup: lookupOf(url),
        notices: flight.notices,
        recovered: false,
        reread: false,
      },
      request: keyOf(request),
      flight,
    });
  };
  const codeOf = async (response: Response): Promise<string | null> => {
    const answer: { detail?: unknown } | null = await response.json().catch(() => null);
    const detail = String(answer?.detail);
    return ERROR_CODE.test(detail) ? detail : null;
  };
  const onRequest = (request: Request) => {
    if (STREAMS.has(request.resourceType())) return;
    started += 1;
    const page = pageOf(request);
    begun.push({ page, address: addressOf(request) });
    flying.set(request, {
      page,
      notices: notices.length,
      begun: started,
      at: performance.now(),
    });
  };
  const landed = (request: Request): Flight =>
    flying.get(request) ?? { page: pageOf(request), notices: 0, begun: 0, at: 0 };
  const onFinished = async (request: Request) => {
    const flight = landed(request);
    const failure = { ...flight, begun: started };
    const response = await request.response().catch(() => null);
    const code = response?.status() === 409 ? await codeOf(response) : null;
    flying.delete(request);
    if (!response) return;
    const status = response.status();
    if (status >= 400 || CHANGES.has(request.method()))
      said.push(`${addressOf(request)} answered ${status}${code ? ` ${clean(code)}` : ""}`);
    if (status >= 400) return failed(request, failure, `status ${status}`, code);
    if (request.method() === "GET" && new URL(request.url()).pathname === LIST)
      lists.set(flight.page, Math.max(flight.begun, lists.get(flight.page) ?? 0));
    for (const { problem, request: key } of problems)
      if (problem.kind === "request" && key === keyOf(request)) problem.recovered = true;
  };
  const onFailed = (request: Request) => {
    const flight = { ...landed(request), begun: started };
    flying.delete(request);
    const reason = request.failure()?.errorText ?? "failed";
    said.push(`${addressOf(request)} got no answer: ${clean(reason)}`);
    if (reason !== "net::ERR_ABORTED") failed(request, flight, reason);
  };
  const onError = (error: { error(): Error }) =>
    problems.push({
      problem: { kind: "page-error", text: clean(error.error().message) },
      request: null,
      flight: null,
    });
  const onConsole = (message: { type(): string; text(): string }) => {
    if (message.type() !== "error" || message.text().startsWith("Failed to load resource")) return;
    problems.push({
      problem: { kind: "console-error", text: clean(message.text()) },
      request: null,
      flight: null,
    });
  };

  await context.exposeBinding("reportNoticeToObserver", (_source, text: string) => {
    notices.push(clean(text));
    said.push(`notice: ${clean(text)}`);
  });
  await context.addInitScript(reportNotices);
  for (const page of context.pages()) await page.evaluate(reportNotices);
  context.on("request", onRequest);
  context.on("requestfinished", onFinished);
  context.on("requestfailed", onFailed);
  context.on("weberror", onError);
  context.on("console", onConsole);
  context.on("page", (page) => {
    page
      .waitForLoadState()
      .then(() => page.evaluate(reportNotices))
      .catch(() => undefined);
    page.on("close", () => {
      for (const [request, owner] of flying) if (owner.page === page) flying.delete(request);
    });
  });

  return {
    evidence: (): Evidence => {
      for (const { problem, flight } of problems) {
        if (problem.kind !== "request" || !flight?.page) continue;
        const { page, begun } = flight;
        if (hasLeftLibrary(page) || (lists.get(page) ?? 0) > begun) problem.reread = true;
      }
      return { problems: problems.map(({ problem }) => problem), notices: [...notices] };
    },
    said: () => [...said],
    flying: (page: Page) => [...flying].filter(([, owner]) => owner.page === page).length,
    started: () => started,
    unended: (page: Page, since: number): Unended | null => {
      const own = begun.slice(since).filter((one) => one.page === page);
      const alike = Map.groupBy(own, ({ address }) => address);
      const loops = [...alike].filter(([, { length }]) => length > TIMED);
      if (loops.reduce((sum, [, { length }]) => sum + length, 0) >= ENDLESS) {
        const names = loops.map(([address]) => address).toSorted();
        return { found: `${names.join(", ")} is asked for again and again`, request: null };
      }
      const old = [...flying].find(
        ([request, owner]) =>
          owner.page === page &&
          performance.now() - owner.at >= oldMs &&
          !FILE.test(addressOf(request)),
      );
      return old ? { found: `${addressOf(old[0])} is not answered`, request: old[1].begun } : null;
    },
    forget: (judged: Problem[]) => {
      const left = problems.filter(({ problem }) => !judged.includes(problem));
      problems.splice(0, Infinity, ...left);
    },
    close: () => {
      context.off("request", onRequest);
      context.off("requestfinished", onFinished);
      context.off("requestfailed", onFailed);
      context.off("weberror", onError);
      context.off("console", onConsole);
    },
  };
}
