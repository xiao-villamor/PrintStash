import { useCallback, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { peekCachedAssetUrl, type AssetPriority } from "@/lib/asset-cache";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import {
  markThumbnailPresented,
  thumbnailDelivery,
  wasThumbnailPresented,
  type ThumbnailDelivery,
} from "@/lib/thumbnail-delivery";
import { useAuthenticatedAsset } from "@/lib/use-authenticated-asset-url";
import { useViewportAdmission } from "@/lib/use-viewport-admission";
import { cn } from "@/lib/utils";

/**
 * Whether any of the image shows, as the browser's next intersection pass sees
 * it. Measuring the image's box here instead forced a layout for every decoded
 * thumbnail while a freshly opened grid was still settling.
 */
function onScreen(image: HTMLImageElement): Promise<boolean> {
  if (globalThis.IntersectionObserver === undefined) return Promise.resolve(true);
  return new Promise((resolve) => {
    const observer = new IntersectionObserver(([entry]) => {
      observer.disconnect();
      resolve(entry?.isIntersecting ?? false);
    });
    observer.observe(image);
  });
}

/** A source already in memory: its card paints it without waiting for admission. */
function presentedSource(delivery: ThumbnailDelivery | null): string | null {
  if (delivery?.kind === "direct") return wasThumbnailPresented(delivery.url) ? delivery.url : null;
  if (delivery?.kind === "leased") return peekCachedAssetUrl(delivery.path);
  return null;
}

// Direct images take the browser's own priority; leased ones queue in the asset cache.
const fetchPriority = {
  intent: "high",
  primary: "auto",
  background: "low",
  speculative: "low",
} as const;

/** Viewport admission owns laziness; an admitted image decodes without another visibility gate. */
export function ProtectedThumbnail({
  path,
  alt,
  placeholder,
  loadingPlaceholder,
  className,
  imageClassName,
  fade = false,
  eager = false,
  priority = "primary",
  previewView,
  children,
}: {
  path: string | null | undefined;
  alt: string;
  placeholder: ReactNode;
  /** Loading stays distinct from a genuinely missing or failed preview. */
  loadingPlaceholder?: ReactNode;
  className?: string;
  imageClassName?: string;
  fade?: boolean;
  eager?: boolean;
  /** Collection mosaics are "background": they never delay the cards' own images. */
  priority?: AssetPriority;
  /** Names the presented Model view, when this image is one of several. */
  previewView?: string;
  children?: ReactNode;
}) {
  const delivery = path ? thumbnailDelivery(path) : null;
  // A new session asks for direct images again, under its own cookie.
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, () => 0);
  // Capture reuse before admission starts a download. A remounted cached image
  // stays visible; a replacement image still gets its own reveal.
  const [cachedSource, setCachedSource] = useState(() => ({
    path,
    session,
    url: presentedSource(delivery),
  }));
  // Bytes that decode while their frame is on screen fade in; bytes admitted
  // ahead of the reader decode off screen and are simply there when it arrives.
  // A grid scrolled at speed would otherwise run a fade per card it passes.
  const [decoded, setDecoded] = useState<{ source: string; onScreen: boolean } | null>(null);
  // The fade, once finished, leaves no transition and no cover behind it.
  const [faded, setFaded] = useState<string | null>(null);
  const [failedSource, setFailedSource] = useState<string | null>(null);
  if (cachedSource.path !== path || cachedSource.session !== session) {
    setCachedSource({ path, session, url: presentedSource(delivery) });
    // The same URL under a new session is a new request with its own outcome.
    if (cachedSource.session !== session) {
      setDecoded(null);
      setFaded(null);
      setFailedSource(null);
    }
  }
  // Admission gates downloads. Bytes already in memory need no gate: a card
  // remounted by a reflow paints its thumbnail in its first frame, not after
  // an intersection round trip that leaves a blank frame.
  const { ref, admitted: inView } = useViewportAdmission(
    !!path && !eager && cachedSource.url === null,
  );
  const admitted = eager || inView || cachedSource.url !== null;
  const asset = useAuthenticatedAsset(
    delivery?.kind === "leased" ? delivery.path : null,
    admitted,
    priority,
  );
  const directUrl = delivery?.kind === "direct" ? delivery.url : null;
  const url = !admitted || !delivery ? null : delivery.kind === "leased" ? asset.url : delivery.url;
  const ready = url !== null && decoded?.source === url;
  const reveal = fade && url !== cachedSource.url;
  const fading = reveal && ready && decoded.onScreen && faded !== url;
  const covered = reveal && (!ready || fading);
  const failed = asset.status === "failed" || (url !== null && failedSource === url);
  const cover = path && !failed ? (loadingPlaceholder ?? placeholder) : placeholder;

  // The ref and load event can both arrive before the first decode resolves.
  // The keyed element identifies the source and session for this attempt.
  const decoding = useRef<{ image: HTMLImageElement; loaded: boolean } | null>(null);
  const decode = useCallback(
    async function decodeImage(image: HTMLImageElement, loaded = false) {
      const source = image.getAttribute("src");
      if (!source) return;
      if (decoding.current?.image === image) {
        if (loaded) decoding.current.loaded = true;
        return;
      }
      const attempt = { image, loaded };
      decoding.current = attempt;
      const finalAttempt = loaded || image.complete;
      try {
        // decode() exists on the supported browser floor. jsdom has no decoder.
        await image.decode?.();
        if (image.isConnected && image.getAttribute("src") === source) {
          // Only a fading image asks where it is.
          const shown = reveal && (await onScreen(image));
          if (!image.isConnected || image.getAttribute("src") !== source) return;
          if (source === directUrl) markThumbnailPresented(source);
          setDecoded({ source, onScreen: shown });
          setFailedSource((failed) => (failed === source ? null : failed));
        }
      } catch {
        if (
          decoding.current !== attempt ||
          !image.isConnected ||
          image.getAttribute("src") !== source
        )
          return;
        decoding.current = null;
        // An early decode can reject before loading begins. If load already
        // arrived, consume it now, otherwise the event will retry normally.
        if (finalAttempt) setFailedSource(source);
        else if (attempt.loaded) void decodeImage(image, true);
      }
    },
    [reveal, directUrl],
  );
  const bindImage = useCallback(
    (image: HTMLImageElement | null) => {
      if (!image || image.getAttribute("src") !== url) return;
      // Admission already owns network priority. Start decoding as soon as this
      // source is attached, without waiting for a later image load event.
      if (image.decode !== undefined || (image.complete && image.naturalWidth > 0))
        void decode(image);
    },
    [decode, url],
  );

  return (
    <div
      ref={ref}
      className={cn(fade && "relative", className)}
      data-library-thumbnail={!path ? "missing" : failed ? "failed" : ready ? "ready" : "pending"}
    >
      {url && !failed ? (
        <img
          key={`${session}:${url}`}
          src={url}
          alt={alt}
          data-preview-view={previewView}
          draggable={false}
          loading="eager"
          fetchPriority={fetchPriority[priority]}
          decoding="async"
          className={cn(
            imageClassName,
            reveal && !ready && "opacity-0",
            fading && "thumbnail-reveal transition-opacity duration-slow ease-out",
            fading && loadingPlaceholder && "library-thumbnail-fill",
          )}
          onTransitionEnd={(event) => {
            if (event.propertyName === "opacity") setFaded(event.currentTarget.getAttribute("src"));
          }}
          onError={(event) => setFailedSource(event.currentTarget.getAttribute("src"))}
          onLoad={(event) => {
            void decode(event.currentTarget, true);
          }}
          ref={bindImage}
        />
      ) : (
        cover
      )}
      {url && !failed && covered && (
        <div
          aria-hidden
          className={cn(
            "pointer-events-none absolute inset-0 transition-opacity duration-slow ease-out",
            loadingPlaceholder && "library-thumbnail-fill",
            ready ? "opacity-0" : "opacity-100",
          )}
        >
          {cover}
        </div>
      )}
      {children}
    </div>
  );
}
