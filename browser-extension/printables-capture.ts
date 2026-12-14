import { downloadProgress, type ByteProgress } from "./transfer-progress.ts";
import { CAPTURE_MAX_FILES } from "./capture-transport.ts";
import {
  buildBrowserCaptureMessage,
  readBoundedMetadataResponse,
  type BrowserCaptureMessage,
} from "./capture-adapter.ts";
import { CaptureFailure, isAbort, providerFailure } from "./capture-failure.ts";
import type { BrowserCaptureFile } from "./capture-transport.ts";
import {
  PAGE_REQUEST_DEADLINE_MS,
  manualFileDraft,
  type CaptureCandidate,
  type ProviderAdapter,
  type ProviderPage,
  type ProviderTransfer,
  type VisiblePage,
} from "./provider-adapter.ts";

/**
 * The Printables browser boundary.
 *
 * The functions in this module are deliberately split in two. Metadata is
 * acquired before selection, while signed links are resolved only after the
 * user confirms a selection. Neither MAIN-world function returns a provider
 * payload; the first returns a bounded metadata DTO and the second returns
 * only the selected link identities and links.
 */

export const PRINTABLES_GRAPHQL_ENDPOINT = "https://api.printables.com/graphql/";
export const PRINTABLES_METADATA_PERMISSION_ORIGIN = "https://api.printables.com/*";
export const PRINTABLES_METADATA_FIXTURE_VERSION = "printables-graphql-metadata-v2";
export const PRINTABLES_METADATA_ADAPTER_VERSION = "printables-graphql-v2";

export const PRINTABLES_METADATA_QUERY = `
query ($id: ID!) {
  print(id: $id) {
    id
    name
    description
    summary
    datePublished
    modified
    user { id publicUsername handle }
    tags { name }
    license { name }
    stls { id name fileSize }
    gcodes { id name fileSize }
    slas { id name fileSize }
    otherFiles { id name fileSize }
    downloadPacks { id fileType fileSize }
  }
}`;

export const PRINTABLES_LINK_MUTATION = `
mutation ($printId: ID!, $source: DownloadSourceEnum!, $fileType: DownloadFileTypeEnum, $id: ID, $files: [DownloadFileInput!]) {
  getDownloadLink(printId: $printId, source: $source, fileType: $fileType, id: $id, files: $files) {
    ok
    output { link files { id link } }
  }
}`;

export const PRINTABLES_MAX_RESPONSE_BYTES = 512 * 1024;
/** Public file catalogues can contain thousands of individually printable parts.
 * The response byte limit, link limit and per-import limit are independent. */
export const PRINTABLES_MAX_FILES = 5000;
const PRINTABLES_MAX_LINKS = 256;
export const PRINTABLES_MAX_FILE_NAME_BYTES = 255;
export const PRINTABLES_MAX_FILE_SIZE_BYTES = 512 * 1024 * 1024;
const PRINTABLES_MAX_DEPTH = 12;
const PRINTABLES_MAX_NODES = 32_768;
const PRINTABLES_MAX_ARRAY_ITEMS = 4096;

export type PrintablesFileType = "stl" | "gcode" | "sla" | "other" | "pack";

export interface PrintablesMetadataFile {
  id: string;
  filename: string;
  fileType: PrintablesFileType;
  sizeBytes?: number;
  listedBytes?: number;
}

export interface PrintablesSourceMetadata {
  title?: string;
  description?: string;
  instructions?: string;
  creatorName?: string;
  creatorId?: string;
  creatorUrl?: string;
  tags?: string[];
  publishedAt?: string;
  updatedAt?: string;
  licenseCode?: string;
  licenseUrl?: string;
  licenseText?: string;
}

export interface PrintablesMetadataResponse {
  fixtureVersion: typeof PRINTABLES_METADATA_FIXTURE_VERSION;
  sourceItemId: string;
  source: PrintablesSourceMetadata;
  files: PrintablesMetadataFile[];
}

export type PrintablesFailureCode =
  | "auth_required"
  | "challenge"
  | "cors_failure"
  | "contract_changed"
  | "response_too_large"
  | "response_too_deep"
  | "too_many_files"
  | "request_failed";

export interface PrintablesMetadataPageResult {
  ok: boolean;
  metadata?: PrintablesMetadataResponse;
  code?: PrintablesFailureCode;
}

export interface PrintablesSelectedFile {
  id: string;
  filename: string;
  fileType: PrintablesFileType;
  sizeBytes?: number;
}

export interface PrintablesResolvedLink {
  id: string;
  url: string;
}

function printablesFileFailure(problem: string): CaptureFailure {
  return new CaptureFailure(
    "capture_download_failed",
    `${problem} Choose a downloaded Printables file to attach it in Pending Imports.`,
    "attach_file",
    { provider: "Printables", providerCode: "invalid_file_data" },
  );
}

export async function readBoundedPrintablesResponse(
  response: Response,
  expectedSize?: number,
  signal?: AbortSignal,
  progress?: ByteProgress,
): Promise<Blob> {
  if (signal?.aborted) throw new DOMException("The operation was aborted.", "AbortError");
  if (
    expectedSize !== undefined &&
    (!Number.isSafeInteger(expectedSize) ||
      expectedSize < 0 ||
      expectedSize > PRINTABLES_MAX_FILE_SIZE_BYTES)
  ) {
    throw printablesFileFailure("Printables file is too large.");
  }
  const contentLengthHeader = response.headers.get("Content-Length");
  if (contentLengthHeader !== null) {
    const contentLength = Number(contentLengthHeader);
    if (
      !Number.isSafeInteger(contentLength) ||
      contentLength < 0 ||
      contentLength > PRINTABLES_MAX_FILE_SIZE_BYTES ||
      (expectedSize !== undefined && contentLength !== expectedSize)
    ) {
      throw printablesFileFailure("Printables file size changed.");
    }
  }
  if (!response.body) {
    throw printablesFileFailure("Printables did not provide a bounded file stream.");
  }
  const report = downloadProgress(response, progress);
  const reader = response.body.getReader();
  const chunks: ArrayBuffer[] = [];
  let total = 0;
  const abortReader = () => {
    void reader.cancel();
  };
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
      if (
        total > PRINTABLES_MAX_FILE_SIZE_BYTES ||
        (expectedSize !== undefined && total > expectedSize)
      ) {
        await reader.cancel();
        throw printablesFileFailure("Printables file is too large.");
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
  if (expectedSize !== undefined && total !== expectedSize) {
    throw printablesFileFailure("The selected Printables file changed.");
  }
  return new Blob(chunks, {
    type: response.headers.get("Content-Type") || "application/octet-stream",
  });
}

const FILE_BUCKETS: ReadonlyArray<readonly [string, PrintablesFileType]> = [
  ["stls", "stl"],
  ["gcodes", "gcode"],
  ["slas", "sla"],
  ["otherFiles", "other"],
];

/** Printables builds one ZIP per kind; the model files come first. */
export const PRINTABLES_MODEL_PACK_NAME = "Model files.zip";
const PACK_NAMES: ReadonlyArray<readonly [string, string]> = [
  ["MODEL_FILES", PRINTABLES_MODEL_PACK_NAME],
  ["PRINT_FILES", "Print files.zip"],
  ["OTHER_FILES", "Other files.zip"],
];

const SOURCE_FIELD_LIMITS = {
  title: 512,
  description: 64 * 1024,
  instructions: 128 * 1024,
  creatorName: 512,
  creatorId: 255,
  creatorUrl: 2048,
  publishedAt: 64,
  updatedAt: 64,
  licenseCode: 255,
  licenseUrl: 2048,
  licenseText: 64 * 1024,
} as const;

type JsonRecord = { [key: string]: JsonValue };
type JsonValue = null | boolean | number | string | JsonValue[] | JsonRecord;

function record(value: JsonValue): JsonRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value : null;
}

function boundedText(value: unknown, maximum: number): string | undefined {
  if (typeof value !== "string" || !value) return undefined;
  const normalized = value.normalize("NFC").replace(/\r\n?/g, "\n").trim();
  if (
    !normalized ||
    normalized.length > maximum ||
    // oxlint-disable-next-line no-control-regex -- reject control bytes from provider metadata.
    /[\u0000-\u001F\u007F]/.test(normalized) ||
    /<\s*\/?\s*[a-z][^>]*>/i.test(normalized)
  ) {
    return undefined;
  }
  return normalized;
}

function boundedHtmlText(value: unknown, maximum: number): string | undefined {
  if (typeof value !== "string" || !value) return undefined;
  const withoutDangerousBlocks = value.replace(
    /<\s*(script|style)[^>]*>[\s\S]*?(?:<\s*\/\s*\1\s*>|$)/gi,
    "",
  );
  const plain = withoutDangerousBlocks
    .replace(/<\s*br\s*\/?>/gi, "\n")
    .replace(/<\s*\/\s*(p|div|li|h[1-6])\s*>/gi, "\n")
    .replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .normalize("NFC")
    .replace(/\r\n?/g, "\n")
    .replace(/[ \t]+/g, " ")
    .replace(/[ \t]*\n[ \t]*/g, "\n")
    .trim();
  return plain &&
    plain.length <= maximum &&
    // oxlint-disable-next-line no-control-regex -- reject control bytes from provider HTML, retaining line breaks.
    !/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/.test(plain)
    ? plain
    : undefined;
}

function boundedTags(value: unknown): string[] | undefined {
  if (!Array.isArray(value) || value.length > 100) return undefined;
  const tags = value
    .map((entry) => {
      const item = record(entry as JsonValue);
      return boundedText(item?.name, 255)?.toLowerCase();
    })
    .filter((tag): tag is string => Boolean(tag));
  const unique = [...new Set(tags)];
  return unique.length > 0 && unique.length <= 100 ? unique : undefined;
}

function profileUrlFromHandle(value: unknown): string | undefined {
  if (typeof value !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(value)) {
    return undefined;
  }
  return `https://www.printables.com/@${value}`;
}

function boundedFilename(value: unknown): string | undefined {
  if (typeof value !== "string" || !value) return undefined;
  const normalized = value.normalize("NFC").trim();
  const bytes = new TextEncoder().encode(normalized).byteLength;
  if (
    !normalized ||
    bytes > PRINTABLES_MAX_FILE_NAME_BYTES ||
    normalized === "." ||
    normalized === ".." ||
    normalized.includes("/") ||
    normalized.includes("\\") ||
    // oxlint-disable-next-line no-control-regex -- reject control bytes from provider filenames.
    /[\u0000-\u001F\u007F]/.test(normalized)
  ) {
    return undefined;
  }
  return normalized;
}

function boundedId(value: unknown): string | undefined {
  if (typeof value !== "string" && typeof value !== "number") return undefined;
  const normalized = String(value);
  return /^[a-zA-Z0-9._:-]{1,255}$/.test(normalized) ? normalized : undefined;
}

function boundedSize(value: unknown): number | undefined {
  const size = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  return Number.isSafeInteger(size) && size >= 0 && size <= PRINTABLES_MAX_FILE_SIZE_BYTES
    ? size
    : undefined;
}

function boundedUrl(value: JsonValue | undefined): string | undefined {
  if (typeof value !== "string") return undefined;
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.hash) {
      return undefined;
    }
    parsed.search = "";
    return parsed.toString();
  } catch {
    return undefined;
  }
}

function complexityCheck(value: JsonValue, publication?: JsonRecord | null): boolean {
  const queue: Array<{ value: JsonValue; depth: number }> = [{ value, depth: 0 }];
  let nodes = 0;
  while (queue.length) {
    const item = queue.shift();
    if (!item) return false;
    nodes += 1;
    if (nodes > PRINTABLES_MAX_NODES || item.depth > PRINTABLES_MAX_DEPTH) return false;
    if (Array.isArray(item.value)) {
      if (
        item.value.length > PRINTABLES_MAX_ARRAY_ITEMS &&
        (item.value.length > PRINTABLES_MAX_FILES ||
          !publication ||
          !FILE_BUCKETS.some(([bucket]) => publication[bucket] === item.value))
      )
        return false;
      for (const child of item.value) queue.push({ value: child, depth: item.depth + 1 });
      continue;
    }
    if (item.value && typeof item.value === "object") {
      for (const child of Object.values(item.value)) {
        queue.push({ value: child, depth: item.depth + 1 });
      }
    }
  }
  return true;
}

function sourceFromPrint(printObject: JsonRecord): PrintablesSourceMetadata {
  const person = record(printObject.user);
  const license = record(printObject.license);
  const title = boundedText(printObject.name, SOURCE_FIELD_LIMITS.title);
  const description = boundedHtmlText(printObject.description, SOURCE_FIELD_LIMITS.description);
  const summary = boundedHtmlText(printObject.summary, SOURCE_FIELD_LIMITS.description);
  const creatorName = boundedText(person?.publicUsername, SOURCE_FIELD_LIMITS.creatorName);
  const creatorId = boundedId(person?.id);
  const creatorUrl = profileUrlFromHandle(person?.handle);
  const tags = boundedTags(printObject.tags);
  const publishedAt = boundedText(printObject.datePublished, SOURCE_FIELD_LIMITS.publishedAt);
  const updatedAt = boundedText(printObject.modified, SOURCE_FIELD_LIMITS.updatedAt);
  const licenseCode = boundedText(license?.name, SOURCE_FIELD_LIMITS.licenseCode);
  return {
    ...(title ? { title } : {}),
    ...(description || summary ? { description: description ?? summary } : {}),
    ...(creatorName ? { creatorName } : {}),
    ...(creatorId ? { creatorId } : {}),
    ...(creatorUrl ? { creatorUrl } : {}),
    ...(tags ? { tags } : {}),
    ...(publishedAt ? { publishedAt } : {}),
    ...(updatedAt ? { updatedAt } : {}),
    ...(licenseCode ? { licenseCode } : {}),
  };
}

function filesFromPrint(printObject: JsonRecord): PrintablesMetadataFile[] {
  const files: PrintablesMetadataFile[] = [];
  const ids = new Set<string>();
  for (const [bucket, fileType] of FILE_BUCKETS) {
    const entries = printObject[bucket];
    if (!Array.isArray(entries)) continue;
    for (const entry of entries) {
      const file = record(entry);
      if (!file) throw new Error("invalid Printables file");
      const id = boundedId(file.id);
      const filename = boundedFilename(file.name);
      if (!id || !filename || ids.has(id)) throw new Error("duplicate or invalid Printables file");
      const sizeBytes = boundedSize(file.fileSize);
      if (file.fileSize !== undefined && file.fileSize !== null && sizeBytes === undefined) {
        throw new Error("invalid Printables file size");
      }
      ids.add(id);
      files.push({ id, filename, fileType, ...(sizeBytes === undefined ? {} : { sizeBytes }) });
      if (files.length > PRINTABLES_MAX_FILES) throw new TooManyFiles();
    }
  }
  // Keep individual choices searchable even when a ZIP is too large for the server.
  const packs = files.length > CAPTURE_MAX_FILES ? packsFromPrint(printObject) : [];
  return [...packs, ...files];
}

class TooManyFiles extends Error {
  constructor() {
    super("too many Printables files");
  }
}

/** The ZIPs small enough to transfer. */
function packsFromPrint(printObject: Record<string, JsonValue>): PrintablesMetadataFile[] {
  const entries = printObject.downloadPacks;
  if (!Array.isArray(entries)) return [];
  const packs = entries.map((entry) => record(entry));
  return PACK_NAMES.flatMap(([kind, filename]) => {
    const pack = packs.find((candidate) => candidate?.fileType === kind);
    const id = boundedId(pack?.id);
    const listedBytes = boundedSize(pack?.fileSize);
    return id && listedBytes !== undefined
      ? [{ id: `pack:${id}`, filename, fileType: "pack" as const, listedBytes }]
      : [];
  });
}

export function parsePrintablesMetadataResponse(
  value: unknown,
  expectedSourceItemId: string,
): PrintablesMetadataResponse {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Printables metadata response changed.");
  }
  const json = value as JsonValue;
  const root = record(json);
  if (root && root.errors !== undefined) throw new Error("Printables metadata response changed.");
  const data = root ? record(root.data) : null;
  const printObject = data ? record(data.print) : null;
  if (!complexityCheck(json, printObject))
    throw new Error("Printables metadata response is too deep.");
  if (!printObject || boundedId(printObject.id) !== expectedSourceItemId) {
    throw new Error("Printables metadata response changed.");
  }
  const files = filesFromPrint(printObject);
  return {
    fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
    sourceItemId: expectedSourceItemId,
    source: sourceFromPrint(printObject),
    files,
  };
}

/** Fetch public Printables metadata from the extension context, without page credentials. */
export async function requestPrintablesMetadataInExtensionContext({
  fetchImpl = fetch,
  endpoint,
  query,
  sourceItemId,
  fixtureVersion,
  maxResponseBytes,
  signal,
}: {
  fetchImpl?: typeof fetch;
  endpoint: string;
  query: string;
  sourceItemId: string;
  fixtureVersion: string;
  maxResponseBytes: number;
  signal?: AbortSignal;
}): Promise<PrintablesMetadataPageResult> {
  if (fixtureVersion !== PRINTABLES_METADATA_FIXTURE_VERSION) {
    return { ok: false, code: "contract_changed" };
  }
  let response: Response;
  try {
    response = await fetchImpl(endpoint, {
      method: "POST",
      credentials: "omit",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      signal,
      body: JSON.stringify({ query, variables: { id: sourceItemId } }),
    });
  } catch {
    return { ok: false, code: "cors_failure" };
  }
  if (response.status === 401 || response.status === 403) {
    return { ok: false, code: "auth_required" };
  }
  if (!response.ok) return { ok: false, code: "request_failed" };
  let body: string;
  try {
    body = await readBoundedMetadataResponse(response, maxResponseBytes, signal);
  } catch (error) {
    if (error instanceof Error && error.message === "response too large") {
      return { ok: false, code: "response_too_large" };
    }
    return { ok: false, code: "cors_failure" };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return { ok: false, code: "contract_changed" };
  }
  try {
    return {
      ok: true,
      metadata: parsePrintablesMetadataResponse(parsed, sourceItemId),
    };
  } catch (error) {
    if (error instanceof TooManyFiles) return { ok: false, code: "too_many_files" };
    if (error instanceof Error && error.message.includes("too deep")) {
      return { ok: false, code: "response_too_deep" };
    }
    return { ok: false, code: "contract_changed" };
  }
}

export function validatePrintablesMetadataDto(
  value: unknown,
  expectedSourceItemId: string,
): PrintablesMetadataResponse {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Printables metadata response changed.");
  }
  const dto = value as {
    fixtureVersion?: unknown;
    sourceItemId?: unknown;
    source?: unknown;
    files?: unknown;
  };
  if (
    dto.fixtureVersion !== PRINTABLES_METADATA_FIXTURE_VERSION ||
    dto.sourceItemId !== expectedSourceItemId ||
    !dto.source ||
    typeof dto.source !== "object" ||
    Array.isArray(dto.source) ||
    !Array.isArray(dto.files) ||
    dto.files.length > PRINTABLES_MAX_FILES + PACK_NAMES.length
  ) {
    throw new Error("Printables metadata response changed.");
  }
  const files: PrintablesMetadataFile[] = [];
  const ids = new Set<string>();
  for (const value of dto.files) {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new Error("Printables metadata response changed.");
    }
    const file = value as {
      id?: unknown;
      filename?: unknown;
      fileType?: unknown;
      sizeBytes?: unknown;
      listedBytes?: unknown;
    };
    const id = boundedId(file.id);
    const filename = boundedFilename(file.filename);
    if (
      !id ||
      !filename ||
      ids.has(id) ||
      !["stl", "gcode", "sla", "other", "pack"].includes(String(file.fileType))
    ) {
      throw new Error("Printables metadata response changed.");
    }
    const sizeBytes = boundedSize(file.sizeBytes);
    if (file.sizeBytes !== undefined && sizeBytes === undefined) {
      throw new Error("Printables metadata response changed.");
    }
    const listedBytes = boundedSize(file.listedBytes);
    if (file.listedBytes !== undefined && listedBytes === undefined) {
      throw new Error("Printables metadata response changed.");
    }
    ids.add(id);
    files.push({
      id,
      filename,
      fileType: file.fileType as PrintablesFileType,
      ...(sizeBytes === undefined ? {} : { sizeBytes }),
      ...(listedBytes === undefined ? {} : { listedBytes }),
    });
  }
  const source = dto.source as Record<string, unknown>;
  const sourceMetadata: PrintablesSourceMetadata = {};
  for (const [key, maximum] of Object.entries(SOURCE_FIELD_LIMITS)) {
    const rawValue = source[key];
    const valueAtKey =
      key === "description" ? boundedHtmlText(rawValue, maximum) : boundedText(rawValue, maximum);
    if ((key === "creatorUrl" || key === "licenseUrl") && rawValue !== undefined) {
      const safe = boundedUrl(rawValue as JsonValue);
      if (!safe) throw new Error("Printables metadata response changed.");
      sourceMetadata[key as Exclude<keyof PrintablesSourceMetadata, "tags">] = safe;
      continue;
    }
    if (valueAtKey)
      sourceMetadata[key as Exclude<keyof PrintablesSourceMetadata, "tags">] = valueAtKey;
  }
  if (source.tags !== undefined) {
    const tags = Array.isArray(source.tags)
      ? source.tags
          .map((tag) => boundedText(tag, 255)?.toLowerCase())
          .filter((tag): tag is string => Boolean(tag))
      : [];
    const uniqueTags = [...new Set(tags)];
    if (uniqueTags.length === 0 || uniqueTags.length > 100) {
      throw new Error("Printables metadata response changed.");
    }
    sourceMetadata.tags = uniqueTags;
  }
  return {
    fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
    sourceItemId: expectedSourceItemId,
    source: sourceMetadata,
    files,
  };
}

export function selectedGroups(files: readonly PrintablesSelectedFile[]) {
  const groups: Array<{ fileType: PrintablesFileType; ids: string[] }> = [];
  const byType = new Map<PrintablesFileType, { fileType: PrintablesFileType; ids: string[] }>();
  for (const file of files) {
    let group = byType.get(file.fileType);
    if (!group) {
      group = { fileType: file.fileType, ids: [] };
      byType.set(file.fileType, group);
      groups.push(group);
    }
    group.ids.push(file.id);
  }
  return groups;
}

function printablesDownloadUrl(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  try {
    const parsed = new URL(value);
    const hostname = parsed.hostname.toLowerCase();
    if (
      parsed.protocol !== "https:" ||
      (hostname !== "printables.com" && !hostname.endsWith(".printables.com")) ||
      parsed.username ||
      parsed.password ||
      parsed.hash
    ) {
      return undefined;
    }
    return parsed.toString();
  } catch {
    return undefined;
  }
}

export function validatePrintablesResolvedLinks(
  selected: readonly PrintablesSelectedFile[],
  value: unknown,
): PrintablesResolvedLink[] {
  if (!selected.length || !Array.isArray(value))
    throw new Error("Printables link mapping changed.");
  const selectedIds = selected.map((file) => file.id);
  if (new Set(selectedIds).size !== selectedIds.length) {
    throw new Error("Printables selection contains duplicate file IDs.");
  }
  const linksById = new Map<string, string>();
  for (const entry of value) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new Error("Printables link mapping changed.");
    }
    const item = entry as { id?: unknown; link?: unknown };
    const id = boundedId(item.id);
    const link = printablesDownloadUrl(item.link);
    if (!id || !link || linksById.has(id) || !selectedIds.includes(id)) {
      throw new Error("Printables link mapping changed.");
    }
    linksById.set(id, link);
  }
  if (linksById.size !== selectedIds.length) throw new Error("Printables link mapping changed.");
  return selectedIds.map((id) => {
    const url = linksById.get(id);
    if (!url) throw new Error("Printables link mapping changed.");
    return { id, url };
  });
}

/** What Printables answered for a link request. */
type PrintablesLinkAnswer =
  | { kind: "denied" }
  | { kind: "links"; entries: Array<{ id: string; link: string }> };

/** `packId` names the one ZIP asked for, whose answer carries a single link. */
function parsePrintablesResolvedLinkPayload(
  value: unknown,
  packId: string | undefined,
): PrintablesLinkAnswer {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Printables link response changed.");
  }
  const root = value as { data?: unknown; errors?: unknown };
  if (Array.isArray(root.errors) && root.errors.length > 0) {
    throw new Error("Printables link response changed.");
  }
  const data =
    root.data && typeof root.data === "object" && !Array.isArray(root.data)
      ? (root.data as { getDownloadLink?: unknown })
      : null;
  const mutation = data?.getDownloadLink;
  if (!mutation || typeof mutation !== "object" || Array.isArray(mutation)) {
    throw new Error("Printables link response changed.");
  }
  // Printables answers 200 with `ok: false` and no output when the request
  // carries no session, or the session may not download this model. That is
  // an access problem on the provider's side, not a changed response.
  if ((mutation as { ok?: unknown }).ok === false) return { kind: "denied" };
  const output = (mutation as { output?: unknown }).output;
  if (!output || typeof output !== "object" || Array.isArray(output)) {
    throw new Error("Printables link response changed.");
  }
  const single = (output as { link?: unknown }).link;
  const entries =
    packId !== undefined && typeof single === "string"
      ? [{ id: packId, link: single }]
      : (output as { files?: unknown }).files;
  if (!Array.isArray(entries) || entries.length > PRINTABLES_MAX_LINKS) {
    throw new Error("Printables link response changed.");
  }
  return {
    kind: "links",
    entries: entries.map((entry) => {
      if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
        throw new Error("Printables link response changed.");
      }
      const item = entry as { id?: unknown; fileId?: unknown; link?: unknown };
      // A ZIP's link answers for the pack asked about, whatever id it repeats.
      const id = packId ?? boundedId(item.id ?? item.fileId);
      const link = printablesDownloadUrl(item.link);
      if (!id || !link) throw new Error("Printables link response changed.");
      return { id, link };
    }),
  };
}

/**
 * Turn what the Printables tab returned into validated links for the selection.
 *
 * The page result is page-controlled. Every link is checked here, in the
 * extension, against the selection and the Printables download hosts.
 */
export function printablesLinksFromPage(
  selected: readonly PrintablesSelectedFile[],
  result: unknown,
): PrintablesResolvedLink[] {
  if (!result || typeof result !== "object" || Array.isArray(result)) {
    throw printablesFailure("printables_links_http", "contract_changed");
  }
  const page = result as { ok?: unknown; code?: unknown; payload?: unknown };
  if (page.ok !== true) {
    const code = PRINTABLES_PAGE_FAILURES.find((known) => known === page.code) ?? "request_failed";
    throw printablesFailure("printables_links_http", code);
  }
  if (!complexityCheck(page.payload as JsonValue)) {
    throw printablesFailure("printables_links_http", "response_too_deep");
  }
  let answer: PrintablesLinkAnswer;
  try {
    const [first] = selected;
    answer = parsePrintablesResolvedLinkPayload(
      page.payload,
      first?.fileType === "pack" ? first.id : undefined,
    );
  } catch (error) {
    throw printablesFailure("printables_links_http", "contract_changed", error);
  }
  if (answer.kind === "denied") throw printablesFailure("printables_links_http", "auth_required");
  try {
    return validatePrintablesResolvedLinks(selected, answer.entries);
  } catch (error) {
    throw printablesFailure("printables_links_http", "contract_changed", error);
  }
}

const PRINTABLES_PAGE_FAILURES: readonly PrintablesFailureCode[] = [
  "auth_required",
  "cors_failure",
  "contract_changed",
  "response_too_large",
  "request_failed",
];

export function printablesFailure(
  diagnosticCode: string,
  code: PrintablesFailureCode,
  cause?: unknown,
): CaptureFailure {
  return providerFailure(
    "Printables",
    diagnosticCode,
    code,
    printablesFailureMessage(code),
    cause === undefined ? {} : { cause },
  );
}

/**
 * Injected into the active Printables tab. This seam returns only the typed
 * GraphQL object and stable failure categories, never response text/payload.
 */
export async function requestPrintablesMetadataInMainWorld(args: {
  endpoint: string;
  query: string;
  sourceItemId: string;
  fixtureVersion: string;
  maxResponseBytes: number;
}): Promise<PrintablesMetadataPageResult> {
  const fixtureVersion = "printables-graphql-metadata-v2";
  const maxFiles = 256;
  const maxNameBytes = 255;
  const maxFileSize = 2 * 1024 * 1024 * 1024;
  const maxDepth = 12;
  const maxNodes = 8192;
  const maxArrayItems = 512;
  const sourceLimits: Record<string, number> = {
    title: 512,
    description: 64 * 1024,
    instructions: 128 * 1024,
    creatorName: 512,
    creatorId: 255,
    creatorUrl: 2048,
    publishedAt: 64,
    updatedAt: 64,
    licenseCode: 255,
    licenseUrl: 2048,
    licenseText: 64 * 1024,
  };
  const asRecord = (value: unknown): Record<string, unknown> | null =>
    value !== null && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null;
  const id = (value: unknown): string | undefined => {
    if (typeof value !== "string" && typeof value !== "number") return undefined;
    const result = String(value);
    return /^[a-zA-Z0-9._:-]{1,255}$/.test(result) ? result : undefined;
  };
  const text = (value: unknown, maximum: number): string | undefined => {
    if (typeof value !== "string" || !value) return undefined;
    const result = value.normalize("NFC").replace(/\r\n?/g, "\n").trim();
    // oxlint-disable-next-line no-control-regex -- reject control bytes before returning metadata.
    return result && result.length <= maximum && !/[\u0000-\u001F\u007F]/.test(result)
      ? result
      : undefined;
  };
  const htmlText = (value: unknown, maximum: number): string | undefined => {
    if (typeof value !== "string" || !value) return undefined;
    const plain = value
      .replace(/<\s*(script|style)[^>]*>[\s\S]*?(?:<\s*\/\s*\1\s*>|$)/gi, "")
      .replace(/<\s*br\s*\/?>/gi, "\n")
      .replace(/<\s*\/\s*(p|div|li|h[1-6])\s*>/gi, "\n")
      .replace(/<[^>]*>/g, "")
      .replace(/&nbsp;/gi, " ")
      .replace(/&amp;/gi, "&")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">")
      .replace(/&quot;/gi, '"')
      .replace(/&#39;|&apos;/gi, "'")
      .normalize("NFC")
      .replace(/\r\n?/g, "\n")
      .replace(/[ \t]+/g, " ")
      .replace(/[ \t]*\n[ \t]*/g, "\n")
      .trim();
    return plain &&
      plain.length <= maximum &&
      // oxlint-disable-next-line no-control-regex -- reject control bytes before returning metadata, retaining line breaks.
      !/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/.test(plain)
      ? plain
      : undefined;
  };
  const handleUrl = (value: unknown): string | undefined =>
    typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(value)
      ? `https://www.printables.com/@${value}`
      : undefined;
  const tagList = (value: unknown): string[] | undefined => {
    if (!Array.isArray(value) || value.length > 100) return undefined;
    const tags = value
      .map((entry) => {
        const item = asRecord(entry);
        return text(item?.name, 255)?.toLowerCase();
      })
      .filter((tag): tag is string => Boolean(tag));
    const unique = [...new Set(tags)];
    return unique.length > 0 && unique.length <= 100 ? unique : undefined;
  };
  const filename = (value: unknown): string | undefined => {
    const result = text(value, maxNameBytes);
    if (!result || new TextEncoder().encode(result).byteLength > maxNameBytes) return undefined;
    return result !== "." && result !== ".." && !result.includes("/") && !result.includes("\\")
      ? result
      : undefined;
  };
  const size = (value: unknown): number | undefined => {
    const result =
      typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
    return Number.isSafeInteger(result) && result >= 0 && result <= maxFileSize
      ? result
      : undefined;
  };
  const bounded = (value: unknown): boolean => {
    const queue: Array<{ value: unknown; depth: number }> = [{ value, depth: 0 }];
    let nodes = 0;
    while (queue.length) {
      const item = queue.shift();
      if (!item || ++nodes > maxNodes || item.depth > maxDepth) return false;
      if (Array.isArray(item.value)) {
        if (item.value.length > maxArrayItems) return false;
        item.value.forEach((child) => queue.push({ value: child, depth: item.depth + 1 }));
      } else if (item.value && typeof item.value === "object") {
        Object.values(item.value).forEach((child) =>
          queue.push({ value: child, depth: item.depth + 1 }),
        );
      }
    }
    return true;
  };
  try {
    if (
      /captcha|verify you are human|access denied/i.test(document.title) ||
      Boolean(document.querySelector('iframe[src*="challenge"], [class*="captcha"]'))
    ) {
      return { ok: false, code: "challenge" };
    }
    const response = await fetch(args.endpoint, {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        query: args.query,
        variables: { id: args.sourceItemId },
      }),
    });
    if (response.status === 401 || response.status === 403)
      return { ok: false, code: "auth_required" };
    if (response.status === 429) return { ok: false, code: "request_failed" };
    if (!response.ok) return { ok: false, code: "request_failed" };
    const body = await response.text();
    if (new TextEncoder().encode(body).byteLength > args.maxResponseBytes) {
      return { ok: false, code: "response_too_large" };
    }
    const parsed: unknown = JSON.parse(body);
    if (!bounded(parsed)) return { ok: false, code: "response_too_deep" };
    const root = asRecord(parsed);
    const data = root ? asRecord(root.data) : null;
    const print = data ? asRecord(data.print) : null;
    if (!print || id(print.id) !== args.sourceItemId || root?.errors) {
      return { ok: false, code: "contract_changed" };
    }
    const files: Array<{
      id: string;
      filename: string;
      fileType: "stl" | "gcode" | "sla" | "other";
      sizeBytes?: number;
    }> = [];
    const seen = new Set<string>();
    for (const [bucket, fileType] of [
      ["stls", "stl"],
      ["gcodes", "gcode"],
      ["slas", "sla"],
      ["otherFiles", "other"],
    ] as const) {
      const entries = print[bucket];
      if (!Array.isArray(entries)) continue;
      for (const entry of entries) {
        const item = asRecord(entry);
        const fileId = item ? id(item.id) : undefined;
        const fileName = item ? filename(item.name) : undefined;
        if (!fileId || !fileName || seen.has(fileId))
          return { ok: false, code: "contract_changed" };
        const fileSize = size(item?.fileSize);
        if (item?.fileSize !== undefined && item.fileSize !== null && fileSize === undefined)
          return { ok: false, code: "contract_changed" };
        seen.add(fileId);
        files.push({
          id: fileId,
          filename: fileName,
          fileType,
          ...(fileSize === undefined ? {} : { sizeBytes: fileSize }),
        });
        if (files.length > maxFiles) return { ok: false, code: "too_many_files" };
      }
    }
    const person = asRecord(print.user);
    const license = asRecord(print.license);
    const source: PrintablesSourceMetadata = {};
    const sourceValues: Record<string, unknown> = {
      title: print.name,
      description: htmlText(print.description, 64 * 1024) ?? htmlText(print.summary, 64 * 1024),
      creatorName: person?.publicUsername,
      creatorId: person?.id,
      creatorUrl: handleUrl(person?.handle),
      publishedAt: print.datePublished,
      updatedAt: print.modified,
      licenseCode: license?.name,
    };
    for (const [key, maximum] of Object.entries(sourceLimits)) {
      const value =
        key === "description"
          ? htmlText(sourceValues[key], maximum)
          : text(sourceValues[key], maximum);
      if (!value) continue;
      if (key === "title") source.title = value;
      else if (key === "description") source.description = value;
      else if (key === "creatorName") source.creatorName = value;
      else if (key === "creatorId") source.creatorId = value;
      else if (key === "creatorUrl") source.creatorUrl = value;
      else if (key === "publishedAt") source.publishedAt = value;
      else if (key === "updatedAt") source.updatedAt = value;
      else if (key === "licenseCode") source.licenseCode = value;
    }
    const tags = tagList(print.tags);
    if (tags) source.tags = tags;
    const metadata = {
      fixtureVersion: fixtureVersion as typeof PRINTABLES_METADATA_FIXTURE_VERSION,
      sourceItemId: args.sourceItemId,
      source,
      files,
    };
    if (args.fixtureVersion !== fixtureVersion) {
      return { ok: false, code: "contract_changed" };
    }
    return { ok: true, metadata };
  } catch {
    return { ok: false, code: "cors_failure" };
  }
}

/**
 * Injected into the Printables tab after the user confirms a selection.
 *
 * The request carries the tab's Printables session. The site can allow a
 * native download while declining this request. Return the bounded answer for the
 * extension to validate, or a transport failure category.
 */
export async function requestPrintablesLinksInMainWorld(
  args: {
    endpoint: string;
    query: string;
    sourceItemId: string;
    maxResponseBytes: number;
  } & (
    | { groups: Array<{ fileType: PrintablesFileType; ids: string[] }>; packId?: never }
    | { packId: string; groups?: never }
  ),
): Promise<
  | { ok: true; payload: unknown }
  | {
      ok: false;
      code:
        | "auth_required"
        | "cors_failure"
        | "contract_changed"
        | "response_too_large"
        | "request_failed";
    }
> {
  let body: string;
  try {
    const response = await fetch(args.endpoint, {
      method: "POST",
      credentials: "include",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({
        query: args.query,
        variables: {
          printId: args.sourceItemId,
          source: "model_detail",
          ...(args.packId === undefined
            ? { files: args.groups }
            : { fileType: "pack", id: args.packId }),
        },
      }),
    });
    if (response.status === 401 || response.status === 403)
      return { ok: false, code: "auth_required" };
    if (!response.ok) return { ok: false, code: "request_failed" };
    body = await response.text();
  } catch {
    return { ok: false, code: "cors_failure" };
  }
  if (new TextEncoder().encode(body).byteLength > args.maxResponseBytes) {
    return { ok: false, code: "response_too_large" };
  }
  try {
    return { ok: true, payload: JSON.parse(body) as unknown };
  } catch {
    return { ok: false, code: "contract_changed" };
  }
}

export function printablesFailureMessage(code: PrintablesFailureCode | undefined): string {
  switch (code) {
    case "auth_required":
      return "Use Download on the Printables Files tab, then choose the file here. Or sign in to Printables and check again.";
    case "challenge":
      return "Printables requires a browser check. Choose a downloaded Printables file to attach it in Pending Imports.";
    case "response_too_large":
    case "response_too_deep":
    case "too_many_files":
      return "This model has too many files to import one by one. Download the ZIP from Printables and attach it here.";
    case "contract_changed":
      return "Printables changed its file response. Choose a downloaded Printables file to attach it in Pending Imports.";
    default:
      return "Printables file capture is unavailable. Choose a downloaded Printables file to attach it in Pending Imports.";
  }
}

function printablesMediaType(filename: string, fileType: PrintablesFileType): string {
  if (fileType === "pack") return "application/zip";
  if (fileType === "gcode") return "text/plain";
  if (fileType === "stl") return "model/stl";
  if (fileType === "sla") return "application/octet-stream";
  if (/\.3mf$/i.test(filename)) return "model/3mf";
  if (/\.stl$/i.test(filename)) return "model/stl";
  if (/\.(?:gcode|gco|g|bgcode)$/i.test(filename)) return "text/plain";
  return "application/octet-stream";
}

/** Download one Printables file from a link `printablesLinksFromPage` accepted. */
export async function downloadPrintablesCandidate(
  candidate: CaptureCandidate,
  link: string,
  transfer: ProviderTransfer,
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): Promise<BrowserCaptureFile> {
  transfer.signal.throwIfAborted();
  if (printablesDownloadUrl(link) === undefined) {
    throw printablesFileFailure("Printables returned an unsupported download host.");
  }
  let response: Response;
  try {
    response = await fetchImpl(link, {
      credentials: "omit",
      cache: "no-store",
      signal: transfer.signal,
    });
  } catch (error) {
    if (isAbort(error)) throw error;
    throw new CaptureFailure(
      "capture_download_failed",
      "Printables could not be reached. Import again, or choose a downloaded Printables file.",
      "retry",
      { provider: "Printables", providerCode: "request_failed", cause: error },
    );
  }
  if (!response.ok) {
    throw new CaptureFailure(
      "capture_download_failed",
      "Printables could not provide the selected file. Attach it manually in Pending Imports.",
      "attach_file",
      { provider: "Printables", providerCode: "request_failed" },
    );
  }
  if (response.url && printablesDownloadUrl(response.url) === undefined) {
    throw printablesFileFailure("Printables redirected the selected file to an unsafe host.");
  }
  const file = await readBoundedPrintablesResponse(
    response,
    candidate.sizeBytes,
    transfer.signal,
    transfer.progress,
  );
  return {
    id: candidate.id,
    file,
    filename: candidate.filename,
    mediaType: printablesMediaType(candidate.filename, candidate.fileType),
  };
}

async function discoverPrintables(
  page: ProviderPage,
  visible: VisiblePage,
  fetchImpl: typeof fetch,
): Promise<BrowserCaptureMessage> {
  const draftPage = { url: page.url, title: visible.pageTitle };
  if (visible.challengeDetected) {
    return manualFileDraft(
      "Printables",
      draftPage,
      printablesFailureMessage("challenge"),
      visible.jsonLd,
    );
  }
  const capture = buildBrowserCaptureMessage({
    provider: "Printables",
    pageUrl: page.url,
    pageTitle: visible.pageTitle,
    jsonLd: visible.jsonLd,
  });
  const sourceItemId = capture.source.source_item_id;
  if (!sourceItemId) {
    return manualFileDraft(
      "Printables",
      draftPage,
      printablesFailureMessage("contract_changed"),
      visible.jsonLd,
    );
  }
  await page.requireOrigins([PRINTABLES_METADATA_PERMISSION_ORIGIN]);
  const deadline = AbortSignal.any([page.signal, AbortSignal.timeout(PAGE_REQUEST_DEADLINE_MS)]);
  const result = await requestPrintablesMetadataInExtensionContext({
    fetchImpl,
    endpoint: PRINTABLES_GRAPHQL_ENDPOINT,
    query: PRINTABLES_METADATA_QUERY,
    sourceItemId,
    fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
    maxResponseBytes: PRINTABLES_MAX_RESPONSE_BYTES,
    signal: deadline,
  });
  page.signal.throwIfAborted();
  if (!result.ok || !result.metadata) {
    throw providerFailure(
      "Printables",
      deadline.aborted ? "printables_metadata_timeout" : "printables_metadata_http",
      result.code ?? "request_failed",
      printablesFailureMessage(result.code),
      { jsonLd: visible.jsonLd },
    );
  }
  let metadata: PrintablesMetadataResponse;
  try {
    metadata = validatePrintablesMetadataDto(result.metadata, sourceItemId);
  } catch (error) {
    throw providerFailure(
      "Printables",
      "printables_metadata_http",
      "contract_changed",
      printablesFailureMessage("contract_changed"),
      { jsonLd: visible.jsonLd, cause: error },
    );
  }
  const enriched = buildBrowserCaptureMessage({
    provider: "Printables",
    pageUrl: page.url,
    pageTitle: visible.pageTitle,
    jsonLd: visible.jsonLd,
    sourceMetadata: metadata.source,
  });
  const candidates = metadata.files.map((file) => ({
    id: file.id,
    filename: file.filename,
    fileType: file.fileType,
    ...(file.sizeBytes === undefined ? {} : { sizeBytes: file.sizeBytes }),
    ...(file.listedBytes === undefined ? {} : { listedBytes: file.listedBytes }),
  }));
  return {
    ...enriched,
    source: { ...enriched.source, adapter_version: PRINTABLES_METADATA_ADAPTER_VERSION },
    state: candidates.length > 0 ? "ready" : "manual_file_required",
    candidates,
    ...(candidates.length > 0
      ? {}
      : {
          message: printablesFailureMessage("contract_changed"),
          manual_file: { mapping: "user_selected_file", source_item_id: sourceItemId },
        }),
  };
}

function selectedPrintablesFiles(selected: readonly CaptureCandidate[]): PrintablesSelectedFile[] {
  return selected.map((candidate) => ({
    id: candidate.id,
    filename: candidate.filename,
    fileType: candidate.fileType,
    ...(candidate.sizeBytes === undefined ? {} : { sizeBytes: candidate.sizeBytes }),
  }));
}

/** Printables reads public metadata directly and resolves links in the signed-in tab. */
export function printablesProvider(
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): ProviderAdapter<string> {
  return {
    label: "Printables",
    discover: (page, visible) => discoverPrintables(page, visible, fetchImpl),
    async resolve(page, draft, selected) {
      const sourceItemId = draft.source.source_item_id;
      if (!sourceItemId) throw printablesFailure("printables_links_http", "contract_changed");
      const files = selectedPrintablesFiles(selected);
      // Each ZIP is asked for by itself; the files are asked for together.
      const requests = [
        ...files.filter((file) => file.fileType === "pack").map((file) => [file]),
        files.filter((file) => file.fileType !== "pack"),
      ].filter((request) => request.length > 0);
      const links: PrintablesResolvedLink[] = [];
      for (const request of requests) {
        const [first] = request;
        const result = await page.inPage(
          requestPrintablesLinksInMainWorld,
          [
            {
              endpoint: PRINTABLES_GRAPHQL_ENDPOINT,
              query: PRINTABLES_LINK_MUTATION,
              sourceItemId,
              maxResponseBytes: PRINTABLES_MAX_RESPONSE_BYTES,
              ...(first?.fileType === "pack"
                ? { packId: first.id.slice("pack:".length) }
                : { groups: selectedGroups(request) }),
            },
          ],
          { diagnosticCode: "printables_links_timeout" },
        );
        links.push(...printablesLinksFromPage(request, result));
      }
      await page.requireOrigins([...new Set(links.map((link) => `${new URL(link.url).origin}/*`))]);
      return new Map(links.map((link) => [link.id, link.url]));
    },
    download: (_page, candidate, link, transfer) =>
      downloadPrintablesCandidate(candidate, link, transfer, fetchImpl),
  };
}
