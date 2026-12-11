/**
 * The contract every marketplace plugs into.
 *
 * A provider adapter owns its site: it reads the publication (`discover`),
 * turns the user's selection into whatever it needs to fetch bytes
 * (`resolve`), and downloads one file (`download`). The capture controller
 * calls `resolve` for the whole selection *before* PrintStash creates a
 * Pending Import, so a provider failure never leaves a draft behind, and calls
 * it again for one file when a signed link has expired mid-transfer.
 *
 * Adapters raise `CaptureFailure`; foreign errors are translated where the
 * adapter understands them. Code that runs in the page is page-controlled:
 * adapters validate everything it returns in the extension.
 */
import type { BrowserProviderAdapter } from "./browser-provider-adapter.ts";
import {
  JSON_LD_MAX_SCRIPT_BYTES,
  JSON_LD_MAX_SCRIPTS,
  JSON_LD_MAX_TOTAL_BYTES,
  buildBrowserCaptureMessage,
  type BrowserCaptureMessage,
} from "./capture-adapter.ts";
import { CaptureFailure, isAbort } from "./capture-failure.ts";
import type { BrowserCaptureFile } from "./capture-transport.ts";
import type { ByteProgress } from "./transfer-progress.ts";
import type { SourceProviderLabel } from "./source-providers.ts";

export type CaptureCandidate = BrowserCaptureMessage["candidates"][number];

/** Default wait for one page-world request: discovery, link resolution. */
export const PAGE_REQUEST_DEADLINE_MS = 30_000;

/** What a provider may do in the user's tab. */
export interface ProviderPage {
  readonly tabId: number;
  readonly url: string;
  readonly title: string;
  readonly signal: AbortSignal;
  /**
   * Run `func` in the page's own world, with the user's session for that site.
   * The page cannot abort the call, so the extension stops waiting at the
   * deadline and reports `diagnosticCode`. A tab the browser cannot script
   * (closed, navigated, restricted) is reported as `failureCode`.
   */
  inPage<A extends unknown[], R>(
    func: (...args: A) => R | Promise<R>,
    args: A,
    options?: { deadlineMs?: number; diagnosticCode?: string; failureCode?: string },
  ): Promise<Awaited<R> | undefined>;
  /**
   * Confirm the browser already granted these origins. Access is requested at
   * the import click; asking again mid-transfer can close the toolbar popup.
   */
  requireOrigins(origins: readonly string[]): Promise<void>;
  /** Tell the user what the provider is waiting for, such as a check on its page. */
  notify(message: string): void;
}

/** One file transfer: its cancellation and byte progress. */
export interface ProviderTransfer {
  readonly signal: AbortSignal;
  readonly progress: ByteProgress;
}

/** What the page exposes without any provider request. */
export interface VisiblePage {
  readonly pageTitle: string;
  readonly challengeDetected: boolean;
  readonly jsonLd: string[];
}

export interface ProviderAdapter<Resolved = unknown> {
  readonly label: SourceProviderLabel;
  /** Read the publication: its source metadata and downloadable files. */
  discover(page: ProviderPage, visible: VisiblePage): Promise<BrowserCaptureMessage>;
  /** Prepare every selected file for download, before anything is sent to PrintStash. */
  resolve(
    page: ProviderPage,
    draft: BrowserCaptureMessage,
    selected: readonly CaptureCandidate[],
  ): Promise<Map<string, Resolved>>;
  download(
    page: ProviderPage,
    candidate: CaptureCandidate,
    resolved: Resolved,
    transfer: ProviderTransfer,
  ): Promise<BrowserCaptureFile>;
}

export function createProviderPage(options: {
  browser: Pick<BrowserProviderAdapter, "scripting" | "permissions">;
  tabId: number;
  url: string;
  title: string;
  signal: AbortSignal;
  notify?: (message: string) => void;
  /** Wait for a page request that names no deadline of its own. */
  defaultDeadlineMs?: number;
}): ProviderPage {
  const { browser, tabId, signal } = options;
  return {
    tabId,
    url: options.url,
    title: options.title,
    signal,
    async inPage(func, args, inPageOptions = {}) {
      const deadlineMs =
        inPageOptions.deadlineMs ?? options.defaultDeadlineMs ?? PAGE_REQUEST_DEADLINE_MS;
      signal.throwIfAborted();
      let timer: ReturnType<typeof setTimeout> | undefined;
      let stop: (() => void) | undefined;
      try {
        const results = await Promise.race([
          browser.scripting.executeScript({
            target: { tabId },
            world: "MAIN",
            func: func as (...args: never[]) => unknown,
            args,
          }),
          new Promise<never>((_resolve, reject) => {
            timer = setTimeout(
              () =>
                reject(
                  new CaptureFailure(
                    inPageOptions.diagnosticCode ?? "capture_page_request_timeout",
                    "The source page did not answer in time. Reload it and import again, or choose a downloaded file.",
                    "attach_file",
                    { providerCode: "timeout" },
                  ),
                ),
              deadlineMs,
            );
            stop = () => reject(new DOMException("The operation was aborted.", "AbortError"));
            signal.addEventListener("abort", stop, { once: true });
          }),
        ]);
        return results[0]?.result as never;
      } catch (error) {
        if (error instanceof CaptureFailure || isAbort(error)) throw error;
        // The browser's message can quote the page or its URL; keep it only as the cause.
        throw new CaptureFailure(
          inPageOptions.failureCode ?? "capture_page_request_failed",
          "The source page could not be read. Reload it and import again, or choose a downloaded file.",
          "attach_file",
          { cause: error },
        );
      } finally {
        if (timer !== undefined) clearTimeout(timer);
        if (stop) signal.removeEventListener("abort", stop);
      }
    },
    notify: options.notify ?? (() => {}),
    async requireOrigins(origins) {
      if (!origins.length) return;
      if (await browser.permissions.contains({ origins: [...origins] })) return;
      throw new CaptureFailure(
        "capture_permission_denied",
        "PrintStash doesn't have access to this site's download host. Import again and allow access, or choose a downloaded file.",
        "attach_file",
        { providerCode: "cors_failure" },
      );
    },
  };
}

/**
 * Read the page's title, challenge markers and bounded JSON-LD.
 * Injected into the page; it must stay self-contained.
 */
export function readVisiblePageInMainWorld(limits: {
  maxScripts: number;
  maxScriptBytes: number;
  maxTotalBytes: number;
}) {
  const pageTitle = document.title;
  const challengeDetected =
    /captcha|verify you are human|access denied/i.test(document.title) ||
    Boolean(document.querySelector('iframe[src*="challenge"], [class*="captcha"]'));
  const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')];
  const safeResult = () => ({ pageTitle, challengeDetected, jsonLd: [] as string[] });
  if (scripts.length > limits.maxScripts) return safeResult();
  const encoder = new TextEncoder();
  const jsonLd: string[] = [];
  let totalBytes = 0;
  for (const script of scripts) {
    const text = script.textContent || "";
    const scriptBytes = encoder.encode(text).byteLength;
    if (scriptBytes > limits.maxScriptBytes || totalBytes + scriptBytes > limits.maxTotalBytes) {
      return safeResult();
    }
    totalBytes += scriptBytes;
    jsonLd.push(text);
  }
  return { pageTitle, challengeDetected, jsonLd };
}

export async function readVisiblePage(page: ProviderPage): Promise<VisiblePage> {
  const visible = await page.inPage(
    readVisiblePageInMainWorld,
    [
      {
        maxScripts: JSON_LD_MAX_SCRIPTS,
        maxScriptBytes: JSON_LD_MAX_SCRIPT_BYTES,
        maxTotalBytes: JSON_LD_MAX_TOTAL_BYTES,
      },
    ],
    {
      diagnosticCode: "capture_visible_capture_timeout",
      failureCode: "capture_visible_capture_failed",
    },
  );
  if (
    !visible ||
    typeof visible.pageTitle !== "string" ||
    !Array.isArray(visible.jsonLd) ||
    !visible.jsonLd.every((entry) => typeof entry === "string")
  )
    return { pageTitle: page.title, challengeDetected: false, jsonLd: [] };
  return {
    pageTitle: visible.pageTitle || page.title,
    challengeDetected: visible.challengeDetected === true,
    jsonLd: visible.jsonLd,
  };
}

/** A draft that keeps the publication's provenance and asks for a downloaded file. */
export function manualFileDraft(
  provider: SourceProviderLabel,
  page: { url: string; title: string },
  message: string,
  jsonLd: readonly string[] = [],
): BrowserCaptureMessage {
  const capture = buildBrowserCaptureMessage({
    provider,
    pageUrl: page.url,
    pageTitle: page.title,
    jsonLd: [...jsonLd],
  });
  return {
    ...capture,
    state: "manual_file_required",
    candidates: [],
    message,
    manual_file: {
      mapping: "user_selected_file",
      source_item_id: capture.source.source_item_id,
    },
  };
}

/** Resolve each candidate independently through one page request per file. */
export async function resolveEach<Resolved>(
  selected: readonly CaptureCandidate[],
  resolveOne: (candidate: CaptureCandidate) => Promise<Resolved>,
): Promise<Map<string, Resolved>> {
  const resolved = new Map<string, Resolved>();
  for (const candidate of selected) resolved.set(candidate.id, await resolveOne(candidate));
  return resolved;
}

/** The same resolution serves every selected file. */
export function sharedResolution<Resolved>(
  selected: readonly CaptureCandidate[],
  value: Resolved,
): Map<string, Resolved> {
  return new Map(selected.map((candidate) => [candidate.id, value]));
}
