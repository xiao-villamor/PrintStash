/**
 * A toolbar popup that opens a native file dialog loses focus, and Chrome on
 * Linux and macOS (and Firefox everywhere) closes it: the chosen file never
 * reaches the popup. The popup hands the capture to a small extension window
 * bound to the same tab instead, where the dialog cannot close the UI.
 *
 * The hand-off lives in extension session storage: memory-only, readable by
 * extension pages and never by content scripts.
 */
import type { CaptureDestination } from "./capture-preferences.ts";
import { CAPTURE_MAX_IMAGES } from "./capture-transport.ts";

export const DETACHED_CAPTURE_KEY = "printstash.detached-capture:v1";
const DETACHED_CAPTURE_MAX_AGE_MS = 10 * 60 * 1000;

interface SessionStorage {
  get(keys: string[]): Promise<Record<string, unknown>>;
  set(values: Record<string, unknown>): Promise<void>;
  remove(keys: string[]): Promise<void>;
}

export interface DetachedCapture<Manual> {
  tabId: number;
  pageUrl: string;
  /** The attach step the popup was showing, or null to pick a cover. */
  manual: Manual | null;
  /** Presence means a reviewed publication, even if the user cleared every file. */
  fileIds?: string[];
  /** Re-read the gallery in the bound tab. Never put its URLs in storage. */
  imageIds?: string[];
  importAgain: boolean;
  collection: CaptureDestination | null;
  tags: string;
  grouped: boolean;
  pieces: boolean;
  savedAt: number;
}

/** Only Chrome on Windows keeps its toolbar popup open behind a file dialog. */
export function popupClosesForFileDialogs(os: string, firefox: boolean): boolean {
  return firefox || os !== "win";
}

/** The window shows the popup page bound to the tab it captures. */
export function detachedCaptureUrl(popupUrl: string, tabId: number): string {
  const url = new URL(popupUrl);
  url.search = "";
  url.hash = "";
  url.searchParams.set("tab", String(tabId));
  return url.href;
}

/** The tab a detached capture window is bound to, or null in the popup and panel. */
export function detachedTabId(pageUrl: string): number | null {
  const value = new URL(pageUrl).searchParams.get("tab");
  if (!value || !/^\d{1,10}$/.test(value)) return null;
  const tabId = Number(value);
  return Number.isSafeInteger(tabId) ? tabId : null;
}

export async function holdDetachedCapture<Manual>(
  session: SessionStorage,
  capture: DetachedCapture<Manual>,
): Promise<void> {
  await session.set({ [DETACHED_CAPTURE_KEY]: capture });
}

function isDestination(value: unknown): value is CaptureDestination {
  return (
    typeof value === "object" &&
    value !== null &&
    "id" in value &&
    Number.isSafeInteger(value.id) &&
    "label" in value &&
    typeof value.label === "string"
  );
}

/**
 * Take the hand-off once. It restores only into the window bound to the same
 * tab and page, and only shortly after the popup handed it over.
 */
export async function takeDetachedCapture<Manual>(
  session: SessionStorage,
  page: { tabId: number; url: string },
  isManual: (value: unknown) => value is Manual,
  now = Date.now(),
): Promise<DetachedCapture<Manual> | null> {
  const value = (await session.get([DETACHED_CAPTURE_KEY]))[DETACHED_CAPTURE_KEY];
  await session.remove([DETACHED_CAPTURE_KEY]);
  if (typeof value !== "object" || value === null) return null;
  const capture = value as Record<string, unknown>;
  if (
    capture.tabId !== page.tabId ||
    capture.pageUrl !== page.url ||
    typeof capture.savedAt !== "number" ||
    now - capture.savedAt < 0 ||
    now - capture.savedAt > DETACHED_CAPTURE_MAX_AGE_MS ||
    typeof capture.tags !== "string" ||
    typeof capture.importAgain !== "boolean" ||
    typeof capture.grouped !== "boolean" ||
    typeof capture.pieces !== "boolean" ||
    (capture.fileIds !== undefined &&
      (capture.manual !== null ||
        !Array.isArray(capture.fileIds) ||
        !capture.fileIds.every((id) => typeof id === "string" && /^[\w.:-]{1,260}$/.test(id)) ||
        new Set(capture.fileIds).size !== capture.fileIds.length)) ||
    (capture.imageIds !== undefined &&
      (!Array.isArray(capture.imageIds) ||
        capture.imageIds.length > CAPTURE_MAX_IMAGES ||
        !capture.imageIds.every((id) => typeof id === "string" && /^[a-f0-9]{64}$/.test(id)))) ||
    (capture.collection !== null && !isDestination(capture.collection)) ||
    (capture.manual !== null && !isManual(capture.manual))
  )
    return null;
  return {
    tabId: page.tabId,
    pageUrl: page.url,
    manual: capture.manual as Manual | null,
    ...(capture.fileIds ? { fileIds: capture.fileIds } : {}),
    ...(capture.imageIds ? { imageIds: capture.imageIds } : {}),
    importAgain: capture.importAgain,
    collection: capture.collection as CaptureDestination | null,
    tags: capture.tags,
    grouped: capture.grouped,
    pieces: capture.pieces,
    savedAt: capture.savedAt,
  };
}
