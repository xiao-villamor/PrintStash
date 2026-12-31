import type { ByteProgress } from "./transfer-progress.ts";
import {
  buildBrowserCaptureMessage,
  type BrowserCaptureMessage,
  type BrowserSourceMetadata,
} from "./capture-adapter.ts";
import { MarketplaceDownloadError, readMarketplaceFile } from "./marketplace-download.ts";
import { isAbort } from "./capture-failure.ts";
import type { ProviderAdapter, ProviderPage, VisiblePage } from "./provider-adapter.ts";

export const MYMINIFACTORY_DOWNLOAD_ORIGINS = [
  "https://www.myminifactory.com/*",
  "https://dl4.myminifactory.com/*",
];
interface MyMiniFactoryPart {
  id: string;
  filename: string;
  guestDownload: boolean;
}

export type MyMiniFactoryPageResult =
  | {
      ok: true;
      publicationId: string;
      loggedIn: boolean;
      files: MyMiniFactoryPart[];
      jsonLd: string[];
      source: BrowserSourceMetadata;
    }
  | { ok: false; code: "contract_changed" };

/** Reads explicit native file forms; unrelated account/CSRF properties are never returned. */
export function readMyMiniFactoryInMainWorld(args: {
  publicationId: string;
}): MyMiniFactoryPageResult {
  const invalid = { ok: false, code: "contract_changed" } as const;
  if (
    location.hostname !== "www.myminifactory.com" ||
    location.pathname !== `/object/${args.publicationId}`
  )
    return invalid;
  const id = args.publicationId.match(/(?:^|-)(\d{1,20})$/)?.[1];
  if (!id) return invalid;
  try {
    const node = document.querySelector(
      'script[type="application/json"][data-component-name="DownloadButton"]',
    );
    const raw = node?.textContent;
    if (!raw || raw.length > 256 * 1024) return invalid;
    const props: unknown = JSON.parse(raw);
    if (
      !props ||
      typeof props !== "object" ||
      !("download_url" in props) ||
      !("isLoggedIn" in props) ||
      typeof props.download_url !== "string" ||
      typeof props.isLoggedIn !== "boolean"
    )
      return invalid;
    const download = new URL(props.download_url, location.origin);
    if (
      download.origin !== location.origin ||
      download.pathname !== `/download/${id}` ||
      download.search ||
      download.hash ||
      download.username ||
      download.password
    )
      return invalid;
    const buttons = [
      ...document.querySelectorAll<HTMLButtonElement>('button[name="downloadfile"][data-file]'),
    ];
    if (!buttons.length || buttons.length > 64) return invalid;
    const files: MyMiniFactoryPart[] = [];
    const ids = new Set<string>();
    for (const button of buttons) {
      const form = button.closest("form"),
        fileId = button.dataset.file,
        filename = button.value;
      if (
        !form ||
        form.method.toLowerCase() !== "get" ||
        !fileId ||
        !/^\d{1,20}$/.test(fileId) ||
        ids.has(fileId) ||
        !filename ||
        filename.length > 240 ||
        filename !== filename.trim() ||
        /[\\/\p{Cc}<>]/u.test(filename) ||
        filename.startsWith(".")
      )
        return invalid;
      const action = new URL(form.action, location.origin);
      if (action.href !== download.href) return invalid;
      // Check the identity and form even for a companion file we cannot import.
      ids.add(fileId);
      if (!/\.(?:stl|3mf|obj|step|stp|zip)$/i.test(filename)) continue;
      // Free publications offer a native "Download Only" action to guests.
      // Require the selected part's own enabled download control as well.
      const guestDownload =
        "buttonText" in props &&
        props.buttonText === "Download" &&
        button.form === form &&
        button.matches('.download-file[type="submit"]:enabled:not([formaction], [formmethod])');
      files.push({ id: fileId, filename, guestDownload });
    }
    if (!files.length) return invalid;
    const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')];
    if (scripts.length > 16) return invalid;
    const jsonLd: string[] = [];
    let total = 0;
    for (const script of scripts) {
      const text = script.textContent;
      if (text === null || text.length > 256 * 1024) return invalid;
      total += text.length;
      if (total > 1024 * 1024) return invalid;
      jsonLd.push(text);
    }
    const source: BrowserSourceMetadata = {};
    const author = document.querySelector<HTMLAnchorElement>(
      '.user-download-container .designerWordFlex .txt-obj-medium a[href^="/users/"]',
    );
    const authorName = author?.textContent?.trim();
    if (authorName && authorName.length <= 512 && !/[\p{Cc}<>]/u.test(authorName)) {
      source.creatorName = authorName;
      const authorUrl = new URL(author!.getAttribute("href")!, location.origin);
      if (
        authorUrl.origin === location.origin &&
        /^\/users\/[^/]+$/.test(authorUrl.pathname) &&
        !authorUrl.search &&
        !authorUrl.hash
      )
        source.creatorUrl = authorUrl.href;
    }
    const license = document.querySelector<HTMLAnchorElement>(
      'table.table-spec a[href="https://www.myminifactory.com/object-licensing"]',
    );
    const licenseText = license?.textContent?.trim();
    if (licenseText && licenseText.length <= 1024 && !/[\p{Cc}<>]/u.test(licenseText)) {
      source.licenseText = licenseText;
      source.licenseUrl = "https://www.myminifactory.com/object-licensing";
    }
    return {
      ok: true,
      source,
      publicationId: args.publicationId,
      loggedIn: props.isLoggedIn,
      files,
      jsonLd,
    };
  } catch {
    return invalid;
  }
}
export function myMiniFactoryCaptureFromPage(
  pageUrl: string,
  result: MyMiniFactoryPageResult,
): BrowserCaptureMessage {
  const capture = buildBrowserCaptureMessage({
    provider: "MyMiniFactory",
    pageUrl,
    jsonLd: result.ok ? result.jsonLd : [],
    sourceMetadata: result.ok ? result.source : undefined,
  });
  if (!result.ok) return capture;
  return {
    ...capture,
    state: "ready",
    candidates: result.files.map((f) => ({
      id: f.id,
      filename: f.filename,
      fileType: /\.stl$/i.test(f.filename) ? "stl" : "other",
    })),
  };
}
/** The native download URL for a selected file, or why it cannot be downloaded. */
export function myMiniFactoryDownloadUrl(
  candidate: BrowserCaptureMessage["candidates"][number],
  result: MyMiniFactoryPageResult,
): string {
  const file =
    result.ok &&
    result.files.find((f) => f.id === candidate.id && f.filename === candidate.filename);
  if (!file)
    throw new MarketplaceDownloadError(
      "MyMiniFactory file selection changed. Reopen the publication and select its files again.",
    );
  if (!result.loggedIn && !file.guestDownload)
    throw new MarketplaceDownloadError(
      "Sign in on MyMiniFactory before downloading, then retry.",
      "sign_in",
    );
  const id = result.publicationId.match(/(?:^|-)(\d{1,20})$/)?.[1];
  if (!id) throw new MarketplaceDownloadError("MyMiniFactory publication identity changed.");
  const url = new URL(`/download/${id}`, "https://www.myminifactory.com");
  url.searchParams.set("downloadfile", candidate.filename);
  return url.href;
}

export async function downloadMyMiniFactoryCandidate(options: {
  candidate: BrowserCaptureMessage["candidates"][number];
  result: MyMiniFactoryPageResult;
  ensureOriginPermissions(origins: string[]): Promise<void>;
  signal?: AbortSignal;
  progress?: ByteProgress;
  fetchImpl?: typeof fetch;
}) {
  const { candidate, result, signal } = options;
  const url = myMiniFactoryDownloadUrl(candidate, result);
  await options.ensureOriginPermissions(MYMINIFACTORY_DOWNLOAD_ORIGINS);
  signal?.throwIfAborted();
  let response: Response;
  try {
    response = await (options.fetchImpl ?? fetch)(url, {
      credentials: result.ok && result.loggedIn ? "include" : "omit",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (isAbort(error)) throw error;
    throw new MarketplaceDownloadError(
      "MyMiniFactory could not be reached. Import again, or download the file and attach it.",
      "retry",
    );
  }
  if (response.status === 401 || response.status === 403) {
    await response.body?.cancel();
    throw new MarketplaceDownloadError(
      "Download the file on MyMiniFactory and attach it here, or sign in and check again.",
      "sign_in",
    );
  }
  let safe = false;
  try {
    const final = new URL(response.url);
    safe =
      final.protocol === "https:" &&
      final.hostname === "dl4.myminifactory.com" &&
      !final.username &&
      !final.password &&
      !final.port &&
      !final.hash &&
      final.pathname.startsWith("/object-assets/") &&
      /\.(?:stl|3mf|obj|step|stp|zip)$/i.test(final.pathname);
  } catch {
    /* Missing/invalid redirect evidence is not a downloadable file. */
  }
  if (!safe) {
    await response.body?.cancel();
    throw new MarketplaceDownloadError(
      "MyMiniFactory did not return a supported file download. Download it on the source page and attach it here.",
    );
  }
  return readMarketplaceFile(response, candidate, "MyMiniFactory", signal, options.progress);
}

/** MyMiniFactory reads its native file forms in the page and downloads with the site session. */
export function myMiniFactoryProvider(
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): ProviderAdapter<MyMiniFactoryPageResult> {
  return {
    label: "MyMiniFactory",
    async discover(page: ProviderPage, visible: VisiblePage) {
      const capture = buildBrowserCaptureMessage({
        provider: "MyMiniFactory",
        pageUrl: page.url,
        pageTitle: visible.pageTitle,
        jsonLd: visible.jsonLd,
      });
      const publicationId = capture.source.source_item_id;
      if (!publicationId) return capture;
      const result = await page.inPage(readMyMiniFactoryInMainWorld, [{ publicationId }]);
      return result ? myMiniFactoryCaptureFromPage(page.url, result) : capture;
    },
    async resolve(page, draft, selected) {
      const publicationId = draft.source.source_item_id;
      if (!publicationId)
        throw new MarketplaceDownloadError("Reopen the MyMiniFactory publication to continue.");
      const result = await page.inPage(readMyMiniFactoryInMainWorld, [{ publicationId }]);
      if (!result)
        throw new MarketplaceDownloadError("MyMiniFactory file selection could not be checked.");
      for (const candidate of selected) myMiniFactoryDownloadUrl(candidate, result);
      await page.requireOrigins(MYMINIFACTORY_DOWNLOAD_ORIGINS);
      return new Map(selected.map((candidate) => [candidate.id, result]));
    },
    download: (page, candidate, result, transfer) =>
      downloadMyMiniFactoryCandidate({
        candidate,
        result,
        ensureOriginPermissions: (origins) => page.requireOrigins(origins),
        signal: transfer.signal,
        progress: transfer.progress,
        fetchImpl,
      }),
  };
}
