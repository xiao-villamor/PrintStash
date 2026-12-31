import type { ByteProgress } from "./transfer-progress.ts";
import {
  buildBrowserCaptureMessage,
  type BrowserCaptureMessage,
  type BrowserSourceMetadata,
} from "./capture-adapter.ts";
import { MarketplaceDownloadError, downloadMarketplaceFile } from "./marketplace-download.ts";
import type { ProviderAdapter, ProviderPage, VisiblePage } from "./provider-adapter.ts";
import { CULTS_ROUTES } from "./cults-routes.ts";

export const CULTS_DOWNLOAD_ORIGINS = ["https://cults3d.com/*", "https://download.cults3d.com/*"];
type CultsMetadata = { source: BrowserSourceMetadata; jsonLd: string[] };
export type CultsPageResult =
  | (CultsMetadata & {
      ok: true;
      publicationId: string;
      downloadUrl: string | null;
    })
  | (CultsMetadata & { ok: false; code: "manual_file_required" })
  | {
      ok: false;
      code: "contract_changed" | "native_download_required" | "request_failed" | "sign_in_required";
    };

/** Native free-order CSRF stays in the source page; no checkout or payment is performed. */
export async function requestCultsInMainWorld(
  routes: typeof CULTS_ROUTES,
  args: {
    publicationId: string;
    canonicalUrl: string;
    operation: "metadata" | "download";
  },
): Promise<CultsPageResult> {
  const invalid = { ok: false, code: "contract_changed" } as const;
  if (
    location.hostname !== "cults3d.com" ||
    !/^[a-z0-9][a-z0-9_-]{0,200}$/i.test(args.publicationId)
  )
    return invalid;
  const match = location.pathname.match(/^\/([a-z]{2})\/([^/]+)\/[^/]+\/([^/]+)\/?$/);
  if (!match || match[3] !== args.publicationId) return invalid;
  const pagePath = location.pathname;
  const locale = match[1];
  const route = routes[locale];
  if (!route || route.model.toLowerCase() !== match[2].toLowerCase()) return invalid;
  if (locale !== "en") {
    const links = document.head.querySelectorAll('link[rel="alternate"][hreflang="en"]');
    if (links.length !== 1 || links[0].getAttribute("href") !== args.canonicalUrl) return invalid;
  }
  const forms = [...document.querySelectorAll<HTMLFormElement>("main form")];
  const form = forms.find((f) => {
    const url = new URL(f.getAttribute("action") || "", location.origin);
    return (
      f.method.toLowerCase() === "post" &&
      url.origin === location.origin &&
      url.pathname === `/${locale}/free_orders` &&
      url.searchParams.get("creation_slug") === args.publicationId &&
      [...url.searchParams.keys()].length === 1 &&
      !url.hash &&
      !url.username &&
      !url.password
    );
  });
  if (!form && args.operation === "download")
    return { ok: false, code: "native_download_required" };
  const source: BrowserSourceMetadata = {};
  // The MediaObject name can be in a different language from the visible listing.
  const title =
    document.querySelector("main h1")?.textContent?.trim() ||
    document.querySelector<HTMLMetaElement>('meta[property="og:title"]')?.content.trim();
  if (title && title.length <= 512) source.title = title;
  const author = document.querySelector<HTMLAnchorElement>(
    `main h2 a[href^="/${locale}/${route.users}/"]`,
  );
  if (author?.textContent?.trim() && author.textContent.trim().length <= 512) {
    const url = new URL(author.getAttribute("href")!, location.origin);
    if (
      url.origin === location.origin &&
      url.pathname.startsWith(`/${locale}/${route.users}/`) &&
      /^\/[^/]+\/[^/]+\/[^/]+$/.test(url.pathname) &&
      !url.search &&
      !url.hash
    ) {
      source.creatorName = author.textContent.trim();
      source.creatorUrl = url.href;
    }
  }
  const license = document.querySelector<HTMLAnchorElement>(
    `main a[href^="/${locale}/${route.licenses}#"]`,
  );
  if (license?.textContent?.trim() && license.textContent.trim().length <= 1024) {
    const terms = license.closest("ul")?.cloneNode(true) as HTMLElement | undefined;
    terms?.querySelectorAll("svg").forEach((node) => node.remove());
    const text = (
      terms
        ? [...terms.querySelectorAll("li")].map((node) => node.textContent?.trim()).join("; ")
        : license.textContent
    )
      .replace(/\s+/g, " ")
      .trim();
    if (text.length <= 1024) source.licenseText = text;
    source.licenseUrl = new URL(license.getAttribute("href")!, location.origin).href;
  }
  const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')];
  if (scripts.length > 16) return invalid;
  const jsonLd = scripts.map((s) => s.textContent || "");
  if (
    jsonLd.some((s) => s.length > 256 * 1024) ||
    jsonLd.reduce((n, s) => n + s.length, 0) > 1024 * 1024
  )
    return invalid;
  if (!form) return { ok: false, code: "manual_file_required", source, jsonLd };
  const result = {
    ok: true,
    publicationId: args.publicationId,
    source,
    jsonLd,
    downloadUrl: null,
  } as const;
  if (args.operation === "metadata") return result;
  const csrf = form.querySelector<HTMLInputElement>('input[name="authenticity_token"]')?.value;
  if (!csrf || csrf.length > 4096) return invalid;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(new URL(form.getAttribute("action")!, location.origin).href, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      signal: controller.signal,
      body: new URLSearchParams({ authenticity_token: csrf }),
    });
    const final = new URL(response.url);
    if (final.origin === location.origin && final.pathname === `/${locale}/${route.signIn}`) {
      await response.body?.cancel();
      return { ok: false, code: "sign_in_required" };
    }
    if (
      !response.ok ||
      final.origin !== location.origin ||
      !new RegExp(`^/${locale}/orders/\\d+$`).test(final.pathname) ||
      !response.body
    ) {
      await response.body?.cancel();
      return { ok: false, code: "native_download_required" };
    }
    const reader = response.body.getReader(),
      decoder = new TextDecoder();
    let html = "",
      bytes = 0;
    try {
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        bytes += part.value.byteLength;
        if (bytes > 2 * 1024 * 1024) {
          await reader.cancel();
          return invalid;
        }
        html += decoder.decode(part.value, { stream: true });
      }
      html += decoder.decode();
    } finally {
      reader.releaseLock();
    }
    if (location.pathname !== pagePath) return invalid;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const publication = doc.querySelector<HTMLAnchorElement>(
      `main a[data-turbo-target][href*="/${route.model}/"]`,
    );
    if (!publication) return invalid;
    const ordered = new URL(publication.getAttribute("href")!, location.origin);
    if (ordered.origin !== location.origin || ordered.pathname !== pagePath) return invalid;
    const links = [...doc.querySelectorAll<HTMLAnchorElement>('main a[data-turbo="false"]')]
      .map((a) => new URL(a.getAttribute("href") || "", location.origin))
      .filter(
        (u) =>
          u.origin === location.origin &&
          new RegExp(`^/${locale}/downloads/\\d+$`).test(u.pathname) &&
          (!u.search ||
            (u.searchParams.get("creation") === args.publicationId &&
              [...u.searchParams.keys()].length === 1)) &&
          !u.hash &&
          !u.username &&
          !u.password,
      );
    if (links.length !== 1) return invalid;
    const file = await fetch(links[0].href, {
      credentials: "same-origin",
      cache: "no-store",
      signal: controller.signal,
    });
    await file.body?.cancel();
    const url = new URL(file.url);
    if (
      !file.ok ||
      location.pathname !== pagePath ||
      url.protocol !== "https:" ||
      url.hostname !== "download.cults3d.com" ||
      url.port ||
      url.username ||
      url.password ||
      url.hash ||
      !/^\/uploads\/creation_zip\/file\/\d+\/[^/]+\.zip$/.test(url.pathname)
    )
      return invalid;
    return { ...result, downloadUrl: url.href };
  } catch {
    return { ok: false, code: "request_failed" };
  } finally {
    clearTimeout(timer);
  }
}
export function cultsCaptureFromPage(
  pageUrl: string,
  result: CultsPageResult,
): BrowserCaptureMessage {
  const capture = buildBrowserCaptureMessage({
    provider: "Cults",
    pageUrl,
    jsonLd: "jsonLd" in result ? result.jsonLd : [],
    sourceMetadata: "source" in result ? result.source : undefined,
  });
  if (!result.ok) {
    if (result.code === "manual_file_required" && capture.manual_file)
      capture.manual_file.gallery = "opt_in";
    return capture;
  }
  return {
    ...capture,
    state: "ready",
    candidates: [
      {
        id: `cults:${result.publicationId}:archive`,
        filename: `${result.publicationId}.zip`,
        fileType: "other",
      },
    ],
  };
}
export function isCultsArchiveUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return (
      url.protocol === "https:" &&
      url.hostname === "download.cults3d.com" &&
      !url.port &&
      !url.username &&
      !url.password &&
      !url.hash &&
      /^\/uploads\/creation_zip\/file\/\d+\/[^/]+\.zip$/.test(url.pathname)
    );
  } catch {
    return false;
  }
}
/** The archive URL Cults issued for this candidate, or why it cannot be downloaded. */
export function cultsDownloadUrl(
  candidate: BrowserCaptureMessage["candidates"][number],
  result: CultsPageResult,
): string {
  if (!result.ok && result.code === "sign_in_required")
    throw new MarketplaceDownloadError(
      "Sign in to Cults in this tab, then return to the model and check for files again.",
      "sign_in",
    );
  if (
    !result.ok ||
    candidate.id !== `cults:${result.publicationId}:archive` ||
    candidate.filename !== `${result.publicationId}.zip` ||
    !result.downloadUrl
  )
    throw new MarketplaceDownloadError(
      "Open Download on Cults, then check for files again or attach the downloaded archive here.",
    );
  if (!isCultsArchiveUrl(result.downloadUrl))
    throw new MarketplaceDownloadError(
      "Cults did not return a supported archive. Download it on Cults and attach it here.",
    );
  return result.downloadUrl;
}

export async function downloadCultsCandidate(options: {
  candidate: BrowserCaptureMessage["candidates"][number];
  result: CultsPageResult;
  signal?: AbortSignal;
  progress?: ByteProgress;
  fetchImpl?: typeof fetch;
}) {
  const { candidate, result, signal } = options;
  return downloadMarketplaceFile({
    candidate,
    url: cultsDownloadUrl(candidate, result),
    provider: "Cults",
    allowedHosts: ["download.cults3d.com"],
    ensureOriginPermission: async () => {},
    signal,
    fetchImpl: options.fetchImpl,
    progress: options.progress,
  });
}

/** Cults resolves its native free download inside the source page. */
export function cultsProvider(
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): ProviderAdapter<CultsPageResult> {
  return {
    label: "Cults",
    async discover(page: ProviderPage, visible: VisiblePage) {
      const capture = buildBrowserCaptureMessage({
        provider: "Cults",
        pageUrl: page.url,
        pageTitle: visible.pageTitle,
        jsonLd: visible.jsonLd,
      });
      const publicationId = capture.source.source_item_id;
      if (!publicationId) return capture;
      const result = await page.inPage(requestCultsInMainWorld, [
        CULTS_ROUTES,
        { publicationId, operation: "metadata", canonicalUrl: capture.source.canonical_url },
      ]);
      return result ? cultsCaptureFromPage(page.url, result) : capture;
    },
    async resolve(page, draft, selected) {
      const publicationId = draft.source.source_item_id;
      if (!publicationId)
        throw new MarketplaceDownloadError("Reopen the Cults publication to continue.");
      const result = await page.inPage(requestCultsInMainWorld, [
        CULTS_ROUTES,
        { publicationId, operation: "download", canonicalUrl: draft.source.canonical_url },
      ]);
      if (!result) throw new MarketplaceDownloadError("Cults download could not be checked.");
      for (const candidate of selected) cultsDownloadUrl(candidate, result);
      await page.requireOrigins(CULTS_DOWNLOAD_ORIGINS);
      return new Map(selected.map((candidate) => [candidate.id, result]));
    },
    download: (_page, candidate, result, transfer) =>
      downloadCultsCandidate({
        candidate,
        result,
        signal: transfer.signal,
        progress: transfer.progress,
        fetchImpl,
      }),
  };
}
