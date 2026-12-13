import { downloadProgress, type ByteProgress } from "./transfer-progress.ts";
import { buildBrowserCaptureMessage, type BrowserCaptureMessage } from "./capture-adapter.ts";
import type { BrowserCaptureFile } from "./capture-transport.ts";
import { CaptureFailure, isAbort, providerFailure } from "./capture-failure.ts";
import type { ProviderAdapter, ProviderPage, VisiblePage } from "./provider-adapter.ts";

function thingiverseFileFailure(message: string): CaptureFailure {
  return new CaptureFailure("capture_download_failed", message, "attach_file", {
    provider: "Thingiverse",
    providerCode: "invalid_file_data",
  });
}

export const THINGIVERSE_MAX_FILE_SIZE_BYTES = 512 * 1024 * 1024;
export const THINGIVERSE_MAX_METADATA_RESPONSE_BYTES = 1024 * 1024;

const THINGIVERSE_DOWNLOAD_HOSTS = new Set([
  "thingiverse.com",
  "www.thingiverse.com",
  "api.thingiverse.com",
  "cdn.thingiverse.com",
]);
export const THINGIVERSE_PERMISSION_ORIGINS = [
  "https://thingiverse.com/*",
  "https://www.thingiverse.com/*",
  "https://cdn.thingiverse.com/*",
  "https://api.thingiverse.com/*",
];

export type ThingiverseFileType = "stl" | "gcode" | "sla" | "other";

export interface ThingiversePageFile {
  id: string;
  filename: string;
  fileType: ThingiverseFileType;
  url: string;
}

export interface ThingiverseFilesPageResult {
  ok: boolean;
  files?: ThingiversePageFile[];
  code?: "challenge" | "contract_changed" | "request_failed" | "response_too_large" | "timeout";
  reason?: "files_missing" | "invalid_file_data";
}

export type ThingiverseFailureCode =
  | NonNullable<ThingiverseFilesPageResult["code"]>
  | NonNullable<ThingiverseFilesPageResult["reason"]>;

export function thingiverseFailureMessage(code?: ThingiverseFailureCode): string {
  switch (code) {
    case "challenge":
      return "Thingiverse blocked access to its file list. Refresh this page and try again. If the files remain visible but PrintStash still cannot list them, download one and attach it in Pending Imports.";
    case "files_missing":
      return "Thingiverse did not expose its file list. Refresh the Files page, then try again. If it still fails, download one file and attach it in Pending Imports.";
    case "invalid_file_data":
      return "Thingiverse returned file entries without a safe download link. Refresh the Files page and try again, or attach a downloaded file in Pending Imports.";
    case "response_too_large":
      return "Thingiverse returned a file list that was too large to inspect safely. Download one file and attach it in Pending Imports.";
    case "timeout":
      return "Thingiverse took too long to show its file list. Wait for the page to finish loading, then import again, or download one file and attach it in Pending Imports.";
    case "request_failed":
      return "Thingiverse's file service did not respond. Try again, or download one file and attach it in Pending Imports.";
    default:
      return "Thingiverse returned file information PrintStash could not safely use. Refresh the Files page and try again, or attach a downloaded file in Pending Imports.";
  }
}

function candidateId(sourceItemId: string, fileId: string): string {
  return `thingiverse:${sourceItemId}:file:${fileId}`;
}

function isSafeThingiverseUrl(value: string): boolean {
  try {
    const parsed = new URL(value);
    return (
      parsed.protocol === "https:" &&
      !parsed.username &&
      !parsed.password &&
      !parsed.hash &&
      THINGIVERSE_DOWNLOAD_HOSTS.has(parsed.hostname.toLowerCase())
    );
  } catch {
    return false;
  }
}

function validDownloadUrl(value: string, fileId: string): boolean {
  if (!isSafeThingiverseUrl(value)) return false;
  const parsed = new URL(value);
  const pathname = parsed.pathname;
  if (parsed.hostname.toLowerCase() === "cdn.thingiverse.com") {
    return pathname.startsWith("/assets/") && pathname.length > "/assets/".length;
  }
  return (
    pathname === `/download:${fileId}` || new RegExp(`^/files/${fileId}/download/?$`).test(pathname)
  );
}

function validFilename(value: string): boolean {
  return (
    value.length > 0 &&
    value.length <= 255 &&
    value === value.trim() &&
    // oxlint-disable-next-line no-control-regex -- filenames must reject every control byte.
    !/[\\/\0-\x1f\x7f]/.test(value) &&
    !value.startsWith(".") &&
    /\.(?:stl|3mf|obj|gcode|gco|bgcode|ctb|photon|pwmo|step|stp|scad|dxf|svg|amf|ply|zip|rar|7z|pdf|txt)$/i.test(
      value,
    )
  );
}

function fileTypeFor(filename: string): ThingiverseFileType {
  if (/\.stl$/i.test(filename)) return "stl";
  if (/\.(?:gcode|gco|bgcode)$/i.test(filename)) return "gcode";
  if (/\.(?:ctb|photon|pwmo)$/i.test(filename)) return "sla";
  return "other";
}

/** Runs in the page's MAIN world. Keep this function closure-free. */
export async function requestThingiverseFilesInMainWorld(args: {
  sourceItemId: string;
  endpoint: string;
  maxResponseBytes: number;
}): Promise<ThingiverseFilesPageResult> {
  // The Files view fallback gets whatever remains of the caller's 30s page deadline.
  const filesViewDeadline = Date.now() + 25_000;
  const supportedFilename =
    /([^\n<>:"/\\|?*]{1,240}\.(?:stl|3mf|obj|gcode|gco|bgcode|ctb|photon|pwmo|step|stp|scad|dxf|svg|amf|ply|zip|rar|7z|pdf|txt))/i;
  const safeFilename = (value: string | null | undefined): string | undefined => {
    if (!value) return undefined;
    const match = value.trim().match(supportedFilename);
    if (!match) return undefined;
    const filename = match[1].trim();
    // oxlint-disable-next-line no-control-regex -- page filenames must reject every control byte.
    return filename.length <= 255 && !/[\\/\0-\x1f\x7f]/.test(filename) ? filename : undefined;
  };
  const typeFor = (filename: string): ThingiverseFileType => {
    if (/\.stl$/i.test(filename)) return "stl";
    if (/\.(?:gcode|gco|bgcode)$/i.test(filename)) return "gcode";
    if (/\.(?:ctb|photon|pwmo)$/i.test(filename)) return "sla";
    return "other";
  };
  const usableFileUrl = (value: unknown, fileId: string): URL | undefined => {
    if (typeof value !== "string") return undefined;
    let parsed: URL;
    try {
      parsed = new URL(value, window.location.origin);
    } catch {
      return undefined;
    }
    const host = parsed.hostname.toLowerCase();
    if (
      parsed.protocol !== "https:" ||
      parsed.username ||
      parsed.password ||
      parsed.hash ||
      ![
        "thingiverse.com",
        "www.thingiverse.com",
        "api.thingiverse.com",
        "cdn.thingiverse.com",
      ].includes(host)
    ) {
      return undefined;
    }
    if (host === "cdn.thingiverse.com") {
      return parsed.pathname.startsWith("/assets/") && parsed.pathname.length > "/assets/".length
        ? parsed
        : undefined;
    }
    return parsed.pathname === `/download:${fileId}` ||
      new RegExp(`^/files/${fileId}/download/?$`).test(parsed.pathname)
      ? parsed
      : undefined;
  };
  const trustedFileMetadataUrl = (value: unknown): boolean => {
    if (typeof value !== "string" || value.trim().length === 0) return true;
    try {
      const parsed = new URL(value, window.location.origin);
      return (
        parsed.protocol === "https:" &&
        !parsed.username &&
        !parsed.password &&
        !parsed.hash &&
        [
          "thingiverse.com",
          "www.thingiverse.com",
          "api.thingiverse.com",
          "cdn.thingiverse.com",
        ].includes(parsed.hostname.toLowerCase())
      );
    } catch {
      return false;
    }
  };
  if (
    !/^\d{1,20}$/.test(args.sourceItemId) ||
    !Number.isSafeInteger(args.maxResponseBytes) ||
    args.maxResponseBytes < 1 ||
    args.maxResponseBytes > 1024 * 1024
  ) {
    return { ok: false, code: "contract_changed" };
  }
  try {
    const endpoint = new URL(args.endpoint);
    if (
      !["https://thingiverse.com", "https://www.thingiverse.com"].includes(endpoint.origin) ||
      endpoint.pathname !== `/api/v2/things/${args.sourceItemId}/complete` ||
      endpoint.search ||
      endpoint.hash
    ) {
      return { ok: false, code: "contract_changed" };
    }
  } catch {
    return { ok: false, code: "contract_changed" };
  }
  function visibleFiles(doc: Document, page: URL): ThingiverseFilesPageResult | undefined {
    const files: ThingiversePageFile[] = [];
    const seen = new Set<string>();
    const anchors = Array.from(doc.querySelectorAll<HTMLAnchorElement>("a[href]"));
    if (anchors.length > 2_000) return { ok: false, code: "contract_changed" };
    for (const anchor of anchors) {
      let parsed: URL;
      try {
        parsed = new URL(anchor.href, doc.baseURI);
      } catch {
        continue;
      }
      const host = parsed.hostname.toLowerCase();
      if (
        parsed.protocol !== "https:" ||
        parsed.username ||
        parsed.password ||
        parsed.hash ||
        ![
          "thingiverse.com",
          "www.thingiverse.com",
          "api.thingiverse.com",
          "cdn.thingiverse.com",
        ].includes(host)
      ) {
        continue;
      }
      const fileId =
        parsed.pathname.match(/^\/download:(\d{1,20})\/?$/)?.[1] ||
        parsed.pathname.match(/^\/files\/(\d{1,20})\/download\/?$/)?.[1];
      if (!fileId || seen.has(fileId)) continue;
      let filename =
        safeFilename(anchor.download) ||
        safeFilename(anchor.title) ||
        safeFilename(anchor.getAttribute("aria-label")) ||
        safeFilename(anchor.textContent);
      let ancestor: Element | null = anchor.parentElement;
      for (let depth = 0; !filename && ancestor && depth < 4; depth += 1) {
        filename = safeFilename(ancestor.textContent);
        ancestor = ancestor.parentElement;
      }
      if (!filename) continue;
      seen.add(fileId);
      files.push({ id: fileId, filename, fileType: typeFor(filename), url: parsed.toString() });
      if (files.length > 256) return { ok: false, code: "contract_changed" };
    }
    if (files.length > 0) return { ok: true, files };

    // The current React Files view already owns an authenticated/public file list.
    // Inspect only publication-bound props; never return the component or its account state.
    if (
      ["thingiverse.com", "www.thingiverse.com"].includes(page.hostname) &&
      new RegExp(`^/(?:thing:|things/)${args.sourceItemId}(?:/files)?/?$`).test(page.pathname)
    ) {
      const buttons = [
        ...doc.querySelectorAll<HTMLButtonElement>('button[aria-label^="Download "]'),
      ];
      if (buttons.length > 256) return { ok: false, code: "contract_changed" };
      for (const button of buttons) {
        const key = Object.keys(button).find((key) => key.startsWith("__reactFiber$"));
        if (!key) continue;
        type FileFiber = {
          memoizedProps?: { thing?: { id?: unknown; files?: unknown } };
          return?: FileFiber | null;
        };
        let fiber = (button as unknown as Record<string, FileFiber>)[key];
        for (let depth = 0; fiber && depth < 20; depth++) {
          const thing = fiber.memoizedProps?.thing;
          if (thing && String(thing.id) === args.sourceItemId && Array.isArray(thing.files)) {
            if (thing.files.length > 256) return { ok: false, code: "contract_changed" };
            const native: ThingiversePageFile[] = [];
            const nativeIds = new Set<number>();
            for (const file of thing.files) {
              if (
                !file ||
                typeof file !== "object" ||
                !Number.isSafeInteger(file.id) ||
                file.id <= 0 ||
                typeof file.name !== "string" ||
                nativeIds.has(file.id) ||
                !file.name ||
                file.name.length > 255 ||
                file.name !== file.name.trim() ||
                file.name.startsWith(".") ||
                /[\\/<>:"|?*\p{Cc}]/u.test(file.name)
              )
                return { ok: false, code: "contract_changed" };
              // A designer may include the Blender project alongside an STL.
              // Validate the entire listing before trusting any supported subset.
              nativeIds.add(file.id);
              if (safeFilename(file.name) !== file.name) continue;
              native.push({
                id: String(file.id),
                filename: file.name,
                fileType: typeFor(file.name),
                url: `https://www.thingiverse.com/download:${file.id}`,
              });
            }
            if (thing.files.length) return { ok: true, files: native };
          }
          if (!fiber.return) break;
          fiber = fiber.return;
        }
      }
    }
  }

  const current = new URL(window.location.href);
  const visible = visibleFiles(document, current);
  if (visible) return visible;

  async function readFilesView(): Promise<ThingiverseFilesPageResult | undefined> {
    // Returns undefined when this tab cannot host the Files view, and a timeout when
    // the view did not render its list in time (a slow page, not a blocked one).
    const listing = new RegExp(`^/(?:thing:|things/)${args.sourceItemId}/?$`);
    if (current.origin !== new URL(args.endpoint).origin || !listing.test(current.pathname)) {
      return undefined;
    }
    const url = new URL(`/thing:${args.sourceItemId}/files`, current.origin);
    const frame = document.createElement("iframe");
    frame.hidden = true;
    frame.title = "Thingiverse files";
    frame.src = url.href;
    document.body.append(frame);
    try {
      // The Files view renders its file list after its page bundle and ads load,
      // which takes seconds on a busy page.
      while (Date.now() < filesViewDeadline) {
        try {
          const doc = frame.contentDocument;
          const page = doc ? new URL(doc.URL) : null;
          if (doc && page && page.origin === url.origin && page.pathname === url.pathname) {
            const result = visibleFiles(doc, page);
            if (result) return result;
          }
        } catch {
          // A redirect away from the publication cannot supply its files.
          return undefined;
        }
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      return { ok: false, code: "timeout" };
    } finally {
      frame.remove();
    }
  }

  const files: ThingiversePageFile[] = [];
  const seen = new Set<string>();

  try {
    const readBoundedJson = async (
      response: Response,
    ): Promise<
      | { ok: true; value: unknown }
      | { ok: false; code: "challenge" | "contract_changed" | "response_too_large" }
    > => {
      const contentLengthValue = response.headers.get("Content-Length");
      if (contentLengthValue !== null) {
        const contentLength = Number(contentLengthValue);
        if (
          !Number.isSafeInteger(contentLength) ||
          contentLength < 0 ||
          contentLength > args.maxResponseBytes
        ) {
          return { ok: false, code: "response_too_large" };
        }
      }
      const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
      if (contentType.includes("text/html")) return { ok: false, code: "challenge" };
      if (!response.body) return { ok: false, code: "contract_changed" };
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let total = 0;
      let body = "";
      try {
        while (true) {
          const next = await reader.read();
          if (next.done) break;
          total += next.value.byteLength;
          if (total > args.maxResponseBytes) {
            await reader.cancel();
            return { ok: false, code: "response_too_large" };
          }
          body += decoder.decode(next.value, { stream: true });
        }
        body += decoder.decode();
      } finally {
        reader.releaseLock();
      }
      try {
        return { ok: true, value: JSON.parse(body) };
      } catch {
        return { ok: false, code: "contract_changed" };
      }
    };
    const safeAccessToken = (value: unknown): string | undefined =>
      typeof value === "string" && /^[A-Za-z0-9._~-]{20,8192}$/.test(value) ? value : undefined;
    let access: string | undefined;
    try {
      const stored = window.localStorage.getItem("tv_access_token");
      if (stored && stored.length <= 12_000) {
        const parsedStored: unknown = JSON.parse(stored);
        access =
          parsedStored && typeof parsedStored === "object" && !Array.isArray(parsedStored)
            ? safeAccessToken((parsedStored as Record<string, unknown>).data)
            : undefined;
      }
    } catch {
      // Storage may be unavailable in hardened browser profiles; the public token fallback remains.
    }

    const requestJson = async (
      endpoint: string,
    ): Promise<
      | { ok: true; value: unknown }
      | {
          ok: false;
          code: "challenge" | "contract_changed" | "request_failed" | "response_too_large";
        }
    > => {
      let response = await fetch(endpoint, {
        credentials: "include",
        cache: "no-store",
        headers: access
          ? { Accept: "application/json", Authorization: `Bearer ${access}` }
          : { Accept: "application/json" },
      });
      if (![401, 403].includes(response.status)) {
        if ([418, 429].includes(response.status)) return { ok: false, code: "challenge" };
        if (!response.ok) return { ok: false, code: "request_failed" };
        return readBoundedJson(response);
      }
      const viewTokenResponse = await fetch(`${new URL(args.endpoint).origin}/api/v2/auth/view`, {
        credentials: "include",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if ([401, 403, 418, 429].includes(viewTokenResponse.status)) {
        return { ok: false, code: "challenge" };
      }
      if (!viewTokenResponse.ok) return { ok: false, code: "request_failed" };
      const viewTokenResult = await readBoundedJson(viewTokenResponse);
      if (!viewTokenResult.ok) return viewTokenResult;
      access =
        viewTokenResult.value &&
        typeof viewTokenResult.value === "object" &&
        !Array.isArray(viewTokenResult.value)
          ? safeAccessToken((viewTokenResult.value as Record<string, unknown>).access)
          : undefined;
      if (!access) return { ok: false, code: "contract_changed" };
      response = await fetch(endpoint, {
        credentials: "include",
        cache: "no-store",
        headers: { Accept: "application/json", Authorization: `Bearer ${access}` },
      });
      if ([401, 403, 418, 429].includes(response.status)) {
        return { ok: false, code: "challenge" };
      }
      if (!response.ok) return { ok: false, code: "request_failed" };
      return readBoundedJson(response);
    };

    const responseResult = await requestJson(args.endpoint);
    if (!responseResult.ok && responseResult.code !== "challenge") return responseResult;
    const findFiles = (
      parsed: unknown,
    ): { ok: true; files?: unknown[] } | { ok: false; code: "contract_changed" } => {
      const queue: Array<{ value: unknown; depth: number }> = Array.isArray(parsed)
        ? []
        : [{ value: parsed, depth: 0 }];
      let nodes = 0;
      let rawFiles: unknown[] | undefined = Array.isArray(parsed) ? parsed : undefined;
      while (queue.length > 0) {
        const entry = queue.shift();
        if (!entry || entry.depth > 6 || ++nodes > 2_048) {
          return { ok: false, code: "contract_changed" };
        }
        if (!entry.value || typeof entry.value !== "object" || Array.isArray(entry.value)) continue;
        const object = entry.value as Record<string, unknown>;
        if (Array.isArray(object.files)) {
          rawFiles = object.files;
          break;
        }
        for (const value of Object.values(object)) {
          if (value && typeof value === "object") {
            queue.push({ value, depth: entry.depth + 1 });
          }
        }
      }
      return { ok: true, files: rawFiles };
    };
    const completeFiles = responseResult.ok ? findFiles(responseResult.value) : undefined;
    const collectSafeFiles = (rawFiles: unknown[] | undefined): boolean => {
      if (!rawFiles || rawFiles.length === 0 || rawFiles.length > 256) return false;
      for (const value of rawFiles) {
        if (!value || typeof value !== "object" || Array.isArray(value)) continue;
        const file = value as Record<string, unknown>;
        const fileId =
          typeof file.id === "number" && Number.isSafeInteger(file.id)
            ? String(file.id)
            : typeof file.id === "string"
              ? file.id
              : "";
        const rawFilename =
          typeof file.name === "string"
            ? file.name.trim()
            : typeof file.filename === "string"
              ? file.filename.trim()
              : undefined;
        const filename = safeFilename(rawFilename);
        if (
          !/^\d{1,20}$/.test(fileId) ||
          seen.has(fileId) ||
          !filename ||
          filename !== rawFilename
        ) {
          continue;
        }
        const urlCandidates = [
          file.direct_url,
          file.download_url,
          file.downloadUrl,
          file.public_url,
          file.url,
        ];
        let parsedUrl: URL | undefined;
        for (const value of urlCandidates) {
          parsedUrl = usableFileUrl(value, fileId);
          if (parsedUrl) break;
        }
        const providerSuppliedUntrustedUrl = urlCandidates.some(
          (value) => !trustedFileMetadataUrl(value),
        );
        if (!parsedUrl && !providerSuppliedUntrustedUrl) {
          parsedUrl = new URL(`https://www.thingiverse.com/download:${fileId}`);
        }
        if (!parsedUrl) continue;
        seen.add(fileId);
        files.push({
          id: fileId,
          filename,
          fileType: typeFor(filename),
          url: parsedUrl.toString(),
        });
      }
      return files.length > 0;
    };
    const completeRawFiles = completeFiles?.ok ? completeFiles.files : undefined;
    if (collectSafeFiles(completeRawFiles)) return { ok: true, files };

    const filesEndpoint = `${new URL(args.endpoint).origin}/api/things/${args.sourceItemId}/files`;
    const filesResult = await requestJson(filesEndpoint);
    if (!filesResult.ok) {
      if (filesResult.code === "challenge" || !responseResult.ok) {
        return (await readFilesView()) ?? filesResult;
      }
      return filesResult;
    }
    const dedicatedFiles = findFiles(filesResult.value);
    const dedicatedRawFiles = dedicatedFiles.ok ? dedicatedFiles.files : undefined;
    if (collectSafeFiles(dedicatedRawFiles)) return { ok: true, files };

    const filesWerePresent =
      (completeRawFiles?.length ?? 0) > 0 || (dedicatedRawFiles?.length ?? 0) > 0;
    return {
      ok: false,
      code: "contract_changed",
      reason: filesWerePresent ? "invalid_file_data" : "files_missing",
    };
  } catch {
    return { ok: false, code: "request_failed" };
  }
}

export function validateThingiverseFiles(result: unknown): ThingiversePageFile[] {
  if (!result || typeof result !== "object" || Array.isArray(result)) {
    throw new Error("Thingiverse file contract changed.");
  }
  const record = result as { ok?: unknown; files?: unknown };
  if (record.ok !== true || !Array.isArray(record.files) || record.files.length > 256) {
    throw new Error("Thingiverse file contract changed.");
  }
  const ids = new Set<string>();
  return record.files.map((value) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new Error("Thingiverse file contract changed.");
    }
    const file = value as Record<string, unknown>;
    if (
      typeof file.id !== "string" ||
      !/^\d{1,20}$/.test(file.id) ||
      ids.has(file.id) ||
      typeof file.filename !== "string" ||
      !validFilename(file.filename) ||
      file.fileType !== fileTypeFor(file.filename) ||
      typeof file.url !== "string" ||
      !validDownloadUrl(file.url, file.id)
    ) {
      throw new Error("Thingiverse file contract changed.");
    }
    ids.add(file.id);
    return {
      id: file.id,
      filename: file.filename,
      fileType: file.fileType as ThingiverseFileType,
      url: file.url,
    };
  });
}

export function thingiverseCaptureFromPage({
  pageUrl,
  pageTitle,
  jsonLd,
  files,
}: {
  pageUrl: string;
  pageTitle?: string;
  jsonLd: string[];
  files: readonly ThingiversePageFile[];
}): BrowserCaptureMessage {
  const capture = buildBrowserCaptureMessage({
    provider: "Thingiverse",
    pageUrl,
    pageTitle,
    jsonLd,
  });
  const sourceItemId = capture.source.source_item_id;
  const candidates = sourceItemId
    ? files.map((file) => ({
        id: candidateId(sourceItemId, file.id),
        filename: file.filename,
        fileType: file.fileType,
      }))
    : [];
  return {
    ...capture,
    state: candidates.length > 0 ? "ready" : "manual_file_required",
    candidates,
    ...(candidates.length > 0
      ? {}
      : {
          message:
            "Thingiverse file links could not be read. Download the files normally, then attach one in Pending Imports.",
          manual_file: { mapping: "user_selected_file" as const, source_item_id: sourceItemId },
        }),
  };
}

async function readBoundedFile(
  response: Response,
  signal?: AbortSignal,
  progress?: ByteProgress,
): Promise<Blob> {
  const contentLengthValue = response.headers.get("Content-Length");
  if (contentLengthValue !== null) {
    const contentLength = Number(contentLengthValue);
    if (
      !Number.isSafeInteger(contentLength) ||
      contentLength < 0 ||
      contentLength > THINGIVERSE_MAX_FILE_SIZE_BYTES
    ) {
      throw thingiverseFileFailure(
        "The selected Thingiverse file is too large. Download it normally, then attach it in Pending Imports.",
      );
    }
  }
  if (!response.body) {
    throw thingiverseFileFailure(
      "Thingiverse did not provide a file stream. Download it normally, then attach it in Pending Imports.",
    );
  }
  const report = downloadProgress(response, progress);
  const reader = response.body.getReader();
  const chunks: ArrayBuffer[] = [];
  let total = 0;
  const abortReader = () => void reader.cancel();
  signal?.addEventListener("abort", abortReader, { once: true });
  try {
    while (true) {
      if (signal?.aborted) {
        await reader.cancel();
        throw new DOMException("The operation was aborted.", "AbortError");
      }
      const next = await reader.read();
      if (next.done) break;
      total += next.value.byteLength;
      if (total > THINGIVERSE_MAX_FILE_SIZE_BYTES) {
        await reader.cancel();
        throw thingiverseFileFailure(
          "The selected Thingiverse file is too large. Download it normally, then attach it in Pending Imports.",
        );
      }
      const copy = new ArrayBuffer(next.value.byteLength);
      new Uint8Array(copy).set(next.value);
      chunks.push(copy);
      report(total);
    }
  } finally {
    signal?.removeEventListener("abort", abortReader);
    reader.releaseLock();
  }
  return new Blob(chunks, {
    type: response.headers.get("Content-Type") || "application/octet-stream",
  });
}

export async function downloadThingiverseCandidate({
  fetchImpl = fetch,
  candidate,
  link,
  ensureOriginPermissions = async () => {},
  signal,
  progress,
}: {
  fetchImpl?: typeof fetch;
  candidate: BrowserCaptureMessage["candidates"][number];
  link: string;
  ensureOriginPermissions?: (origins: string[]) => Promise<void>;
  signal?: AbortSignal;
  progress?: ByteProgress;
}): Promise<BrowserCaptureFile> {
  const fileId = candidate.id.match(/:file:(\d{1,20})$/)?.[1];
  if (!fileId || !validFilename(candidate.filename) || !validDownloadUrl(link, fileId)) {
    throw thingiverseFileFailure(
      "Thingiverse file mapping changed. Download the file normally, then attach it in Pending Imports.",
    );
  }
  await ensureOriginPermissions(THINGIVERSE_PERMISSION_ORIGINS);
  let response: Response;
  try {
    response = await fetchImpl(link, {
      credentials: "include",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (isAbort(error)) throw error;
    throw new CaptureFailure(
      "capture_download_failed",
      "Thingiverse could not be reached. Import again, or download the file and attach it.",
      "retry",
      { provider: "Thingiverse", providerCode: "request_failed", cause: error },
    );
  }
  if (response.status === 401 || response.status === 403 || response.status === 429) {
    throw thingiverseFileFailure(
      "Thingiverse requires a browser check. Complete it in this tab, then try again, or attach the file in Pending Imports.",
    );
  }
  if (!response.ok) {
    throw thingiverseFileFailure(
      "Thingiverse could not provide the selected file. Download it normally, then attach it in Pending Imports.",
    );
  }
  if (response.url && !isSafeThingiverseUrl(response.url)) {
    throw thingiverseFileFailure(
      "Thingiverse redirected the file to an unsafe host. Attach it manually in Pending Imports.",
    );
  }
  const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
  if (contentType.includes("text/html")) {
    throw thingiverseFileFailure(
      "Thingiverse requires a browser check. Complete it in this tab, then try again, or attach the file in Pending Imports.",
    );
  }
  return {
    id: candidate.id,
    file: await readBoundedFile(response, signal, progress),
    filename: candidate.filename,
    mediaType:
      candidate.fileType === "stl"
        ? "model/stl"
        : candidate.fileType === "gcode"
          ? "text/plain"
          : contentType || "application/octet-stream",
  };
}

async function listThingiverseFiles(
  page: ProviderPage,
  sourceItemId: string,
  jsonLd: readonly string[],
): Promise<ThingiversePageFile[]> {
  const result = await page.inPage(
    requestThingiverseFilesInMainWorld,
    [
      {
        sourceItemId,
        endpoint: `${new URL(page.url).origin}/api/v2/things/${encodeURIComponent(sourceItemId)}/complete`,
        maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
      },
    ],
    { diagnosticCode: "thingiverse_links_failed" },
  );
  if (!result?.ok) {
    const code = result?.reason || result?.code || "request_failed";
    throw providerFailure(
      "Thingiverse",
      "thingiverse_links_failed",
      code,
      thingiverseFailureMessage(code),
      { jsonLd },
    );
  }
  try {
    return validateThingiverseFiles(result);
  } catch (error) {
    throw providerFailure(
      "Thingiverse",
      "thingiverse_links_failed",
      "contract_changed",
      thingiverseFailureMessage("contract_changed"),
      { jsonLd, cause: error },
    );
  }
}

/**
 * Thingiverse lists files with their links at discovery. Those links serve the
 * first resolution; a later one (after a failed download) lists them again.
 */
export function thingiverseProvider(
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): ProviderAdapter<string> {
  let discovered = new Map<string, string>();
  const linksById = (sourceItemId: string, files: readonly ThingiversePageFile[]) =>
    new Map(files.map((file) => [candidateId(sourceItemId, file.id), file.url]));
  return {
    label: "Thingiverse",
    async discover(page: ProviderPage, visible: VisiblePage) {
      discovered = new Map();
      const draft = { pageUrl: page.url, pageTitle: visible.pageTitle, jsonLd: visible.jsonLd };
      if (visible.challengeDetected) return thingiverseCaptureFromPage({ ...draft, files: [] });
      const sourceItemId = buildBrowserCaptureMessage({
        provider: "Thingiverse",
        pageUrl: page.url,
        pageTitle: visible.pageTitle,
        jsonLd: visible.jsonLd,
      }).source.source_item_id;
      if (!sourceItemId) return thingiverseCaptureFromPage({ ...draft, files: [] });
      const files = await listThingiverseFiles(page, sourceItemId, visible.jsonLd);
      discovered = linksById(sourceItemId, files);
      return thingiverseCaptureFromPage({ ...draft, files });
    },
    async resolve(page, draft, selected) {
      const sourceItemId = draft.source.source_item_id;
      if (!sourceItemId) {
        throw providerFailure(
          "Thingiverse",
          "thingiverse_links_failed",
          "contract_changed",
          thingiverseFailureMessage("contract_changed"),
        );
      }
      let links = discovered;
      discovered = new Map();
      if (!selected.every((candidate) => links.has(candidate.id))) {
        links = linksById(sourceItemId, await listThingiverseFiles(page, sourceItemId, []));
      }
      const resolved = new Map<string, string>();
      for (const candidate of selected) {
        const link = links.get(candidate.id);
        if (!link) throw thingiverseFileFailure(thingiverseFailureMessage("files_missing"));
        resolved.set(candidate.id, link);
      }
      await page.requireOrigins(THINGIVERSE_PERMISSION_ORIGINS);
      return resolved;
    },
    download: (_page, candidate, link, transfer) =>
      downloadThingiverseCandidate({
        fetchImpl,
        candidate,
        link,
        signal: transfer.signal,
        progress: transfer.progress,
      }),
  };
}
