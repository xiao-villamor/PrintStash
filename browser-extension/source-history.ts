import { vaultFetch } from "./vault-fetch.ts";
import { captureUrlForVault } from "./core.ts";
import { readBoundedMetadataResponse } from "./capture-adapter.ts";
import { captureReviewUrl } from "./capture-result.ts";
import { sourcePublication } from "./source-providers.ts";

export interface SourceUpdateRuntime {
  id: string;
  getURL(path: string): string;
  sendMessage(message: object): Promise<unknown>;
  onMessage: {
    addListener(listener: (message: unknown, sender: { id?: string; url?: string }) => void): void;
  };
}

/**
 * Page panels outlive toolbar and file windows. An extension-only notice asks
 * peers to read their own server. It carries no vault, file links or receipt.
 */
export function sourceUpdates(
  runtime: SourceUpdateRuntime,
  currentPage: () => string | undefined,
  refresh: () => void,
) {
  const type = "printstash-source-updated";
  runtime.onMessage.addListener((message, sender) => {
    if (
      sender.id !== runtime.id ||
      sender.url?.split(/[?#]/, 1)[0] !== runtime.getURL("/popup.html") ||
      !message ||
      typeof message !== "object" ||
      !("type" in message) ||
      message.type !== type ||
      !("provider" in message) ||
      !("itemId" in message)
    )
      return;
    const source = sourcePublication(currentPage() ?? "");
    if (source && source.code === message.provider && source.itemId === message.itemId) refresh();
  });
  return function announce() {
    const source = sourcePublication(currentPage() ?? "");
    if (!source) return;
    // The toolbar may be the only open view.
    void runtime
      .sendMessage({ type, provider: source.code, itemId: source.itemId })
      .catch(() => {});
  };
}

const states = [
  "captured",
  "resolving",
  "review",
  "importing",
  "completed",
  "failed",
  "dismissed",
] as const;
type CaptureState = (typeof states)[number];
export interface PreviousCapture {
  id: number;
  resulting_model_id?: number;
  resulting_multipart_model_id?: number;
  collection_name?: string;
  imported_models?: number;
  updated_at?: string;
  state: CaptureState;
  completion: "complete" | "partial" | null;
}
function isLibraryId(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

export async function previousCaptures(
  vault: string,
  authorization: string,
  sourceUrl: string,
  fetchImpl = vaultFetch,
): Promise<PreviousCapture[]> {
  const source = captureUrlForVault(sourceUrl);
  const response = await fetchImpl(
    `${vault.replace(/\/$/, "")}/api/v1/inbox/capture-source-status?${new URLSearchParams({ source_url: source, limit: "5" })}`,
    {
      headers: { Authorization: `Bearer ${authorization}` },
      signal: AbortSignal.timeout(10_000),
    },
  );
  if (!response.ok) throw new Error("Capture history is unavailable.");
  const value: unknown = JSON.parse(await readBoundedMetadataResponse(response, 32 * 1024));
  if (!Array.isArray(value) || value.length > 5) throw new Error("Invalid capture history.");
  return value.map((item: unknown) => {
    if (
      typeof item !== "object" ||
      item === null ||
      !("id" in item) ||
      typeof item.id !== "number" ||
      !Number.isSafeInteger(item.id) ||
      item.id < 1 ||
      !("state" in item) ||
      !states.includes(item.state as CaptureState) ||
      !("completion" in item) ||
      ![null, "complete", "partial"].includes(item.completion as null | string)
    )
      throw new Error("Invalid capture history.");
    return {
      id: item.id,
      ...("resulting_model_id" in item && isLibraryId(item.resulting_model_id)
        ? { resulting_model_id: item.resulting_model_id }
        : {}),
      ...("resulting_multipart_model_id" in item && isLibraryId(item.resulting_multipart_model_id)
        ? { resulting_multipart_model_id: item.resulting_multipart_model_id }
        : {}),
      ...("collection_name" in item && typeof item.collection_name === "string"
        ? { collection_name: item.collection_name }
        : {}),
      ...("imported_models" in item && isLibraryId(item.imported_models)
        ? { imported_models: item.imported_models }
        : {}),
      ...("updated_at" in item && typeof item.updated_at === "string"
        ? { updated_at: item.updated_at }
        : {}),
      state: item.state as CaptureState,
      completion: item.completion as PreviousCapture["completion"],
    };
  });
}
/** A capture this browser sent, kept so History can follow it from any page. */
export interface RecentCapture {
  vault: string;
  itemId: number;
  title: string;
}

const RECENT_KEY = "recentCaptures";
const RECENT_LIMIT = 10;

interface RecentStorage {
  get(keys: string[]): Promise<Record<string, unknown>>;
  set(values: Record<string, unknown>): Promise<void>;
}

function isRecentCapture(value: unknown): value is RecentCapture {
  return (
    typeof value === "object" &&
    value !== null &&
    "vault" in value &&
    typeof value.vault === "string" &&
    "itemId" in value &&
    Number.isSafeInteger(value.itemId) &&
    "title" in value &&
    typeof value.title === "string"
  );
}

async function storedCaptures(storage: RecentStorage): Promise<RecentCapture[]> {
  const stored = (await storage.get([RECENT_KEY]))[RECENT_KEY];
  return Array.isArray(stored) ? stored.filter(isRecentCapture) : [];
}

/** Newest first, only those sent to `vault`. */
export async function recentCaptures(
  storage: RecentStorage,
  vault: string,
): Promise<RecentCapture[]> {
  return (await storedCaptures(storage)).filter((capture) => capture.vault === vault);
}

export async function rememberCapture(
  storage: RecentStorage,
  capture: RecentCapture,
  signal: AbortSignal,
): Promise<void> {
  const others = (await storedCaptures(storage)).filter(
    (stored) => stored.vault !== capture.vault || stored.itemId !== capture.itemId,
  );
  // A different connection can take over while the old list is in flight.
  if (!signal.aborted)
    await storage.set({ [RECENT_KEY]: [capture, ...others].slice(0, RECENT_LIMIT) });
}

/**
 * Where a finished capture opens: its Multipart Model, or else its Model. A partial
 * result can have either while other files still need review.
 */
export function captureHistoryUrl(
  vault: string,
  item: Pick<PreviousCapture, "id" | "state" | "completion"> & {
    resulting_model_id?: number | null;
    resulting_multipart_model_id?: number | null;
  },
): string {
  if (item.state === "completed" && item.completion !== "partial") {
    if (isLibraryId(item.resulting_multipart_model_id))
      return `${vault}/multipart-models/${item.resulting_multipart_model_id}`;
    if (isLibraryId(item.resulting_model_id)) return `${vault}/models/${item.resulting_model_id}`;
  }
  return captureReviewUrl(vault, item);
}

export function captureHistoryLabel(item: Pick<PreviousCapture, "state" | "completion">): string {
  if (item.completion === "partial") return "Partially imported";
  if (item.state === "completed") return "Imported";
  if (item.state === "failed" || item.state === "review") return "Needs review";
  if (item.state === "dismissed") return "Dismissed";
  if (item.state === "importing") return "Importing";
  return "Pending";
}
