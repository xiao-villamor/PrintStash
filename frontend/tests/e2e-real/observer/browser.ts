import type { BrowserContext, Page, Request } from "@playwright/test";
import type { Problem } from "./judge.ts";
import { redact } from "./redact.ts";

const STREAMS = new Set(["eventsource", "websocket", "media", "ping"]);
const MAX_TEXT = 400;

declare global {
  interface Window {
    reportNoticeToObserver?: (text: string) => void;
    observedDocument?: Document;
  }
}

function reportNotices() {
  const selector =
    '[role="alert"], [aria-live="assertive"], [aria-invalid="true"], [data-sonner-toast][data-type="error"]';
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

export type Evidence = { problems: Problem[]; notices: string[] };

/**
 * Record what goes wrong in every page of a browser context, without credentials.
 *
 * It keeps methods, addresses without their query values, status codes and messages. It
 * never reads headers, cookies or bodies. A request that the page cancelled itself is not
 * a failure, and one that succeeds later is marked as recovered.
 *
 * A tab opened by a page keeps its window and changes its document after the init script ran,
 * so it is asked for notices again once it has loaded.
 */
export async function watchBrowser(context: BrowserContext, secrets: readonly string[] = []) {
  const flying = new Map<Request, { page: Page | null; notices: number }>();
  const problems: { problem: Problem; request: string | null }[] = [];
  const notices: string[] = [];
  let started = 0;
  const clean = (text: string) => redact(text, secrets).slice(0, MAX_TEXT);
  const pageOf = (request: Request) => {
    try {
      return request.frame().page();
    } catch {
      return null;
    }
  };
  const keyOf = (request: Request) => `${request.method()} ${request.url()}`;
  const failed = (request: Request, reason: string, before: number) => {
    const { pathname, search } = new URL(request.url());
    const address = clean(pathname + search);
    problems.push({
      problem: {
        kind: "request",
        method: request.method(),
        address,
        reason: clean(reason),
        notices: before,
        recovered: false,
      },
      request: keyOf(request),
    });
  };
  const onRequest = (request: Request) => {
    if (STREAMS.has(request.resourceType())) return;
    started += 1;
    flying.set(request, { page: pageOf(request), notices: notices.length });
  };
  const onFinished = async (request: Request) => {
    const before = flying.get(request)?.notices ?? 0;
    const status = (await request.response().catch(() => null))?.status();
    flying.delete(request);
    if (status === undefined) return;
    if (status >= 400) return failed(request, `status ${status}`, before);
    for (const { problem, request: key } of problems)
      if (problem.kind === "request" && key === keyOf(request)) problem.recovered = true;
  };
  const onFailed = (request: Request) => {
    const before = flying.get(request)?.notices ?? 0;
    flying.delete(request);
    const reason = request.failure()?.errorText ?? "failed";
    if (reason !== "net::ERR_ABORTED") failed(request, reason, before);
  };
  const onError = (error: { error(): Error }) =>
    problems.push({
      problem: { kind: "page-error", text: clean(error.error().message) },
      request: null,
    });
  const onConsole = (message: { type(): string; text(): string }) => {
    if (message.type() !== "error" || message.text().startsWith("Failed to load resource")) return;
    problems.push({
      problem: { kind: "console-error", text: clean(message.text()) },
      request: null,
    });
  };

  await context.exposeBinding("reportNoticeToObserver", (_source, text: string) => {
    notices.push(clean(text));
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
    evidence: (): Evidence => ({
      problems: problems.map(({ problem }) => problem),
      notices: [...notices],
    }),
    flying: (page: Page) => [...flying].filter(([, owner]) => owner.page === page).length,
    started: () => started,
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
