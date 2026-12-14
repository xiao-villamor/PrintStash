import { accountCachePath } from "@/lib/account-cache-scope";
import { getAssetUrl } from "@/lib/api";
import { isArchiveImagePath } from "@/lib/asset-cache";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";

/**
 * How a protected thumbnail reaches an `<img>`.
 *
 * The browser session is the `printstash_session` cookie, so a same-origin
 * `<img src>` carries the same authorization as an API request. The browser then
 * schedules, prioritizes and decodes thumbnails itself, off the main thread.
 * Fetching each one into a Blob and an object URL cost a script task per image
 * and kept them in a first-come queue while the grid scrolled.
 *
 * Archive previews stay leased: the backend reads them through one admission
 * slot and refuses parallel reads with 429.
 */
export type ThumbnailDelivery =
  | { kind: "direct"; url: string }
  | { kind: "leased"; path: string }
  | { kind: "external"; url: string };

export function thumbnailDelivery(path: string): ThumbnailDelivery {
  if (path.startsWith("https://") || path.startsWith("http://"))
    return { kind: "external", url: path };
  if (isArchiveImagePath(path)) return { kind: "leased", path };
  // The account-scoped URL is what the server lets the browser keep for a day.
  return { kind: "direct", url: getAssetUrl(accountCachePath(path) ?? path) };
}

// Direct thumbnails this session already decoded. A card remounted by the
// virtualizer shows them in its first frame instead of waiting for viewport
// admission. The browser's image cache holds the bytes; this only remembers
// that asking for them again is instant.
const MAX_PRESENTED = 2000;
const presented = new Set<string>();
onAuthChange(() => presented.clear());

export function wasThumbnailPresented(url: string): boolean {
  return presented.has(url);
}

export function markThumbnailPresented(url: string): void {
  presented.delete(url);
  presented.add(url);
  for (const oldest of presented) {
    if (presented.size <= MAX_PRESENTED) break;
    presented.delete(oldest);
  }
}

/**
 * Start a thumbnail before its card renders. The card's `<img>` for the same URL
 * reuses the browser's request. Aborting cancels a download still in flight.
 */
export function preloadThumbnail(path: string, signal: AbortSignal): void {
  const delivery = thumbnailDelivery(path);
  if (delivery.kind !== "direct" || signal.aborted) return;
  const session = getSessionVersion();
  const image = new Image();
  image.fetchPriority = "high";
  const cancel = () => image.removeAttribute("src");
  signal.addEventListener("abort", cancel, { once: true });
  image.src = delivery.url;
  void image.decode().then(
    () => {
      signal.removeEventListener("abort", cancel);
      if (!signal.aborted && getSessionVersion() === session) markThumbnailPresented(delivery.url);
    },
    () => signal.removeEventListener("abort", cancel),
  );
}
