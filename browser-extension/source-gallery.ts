import { readBoundedMetadataResponse } from "./capture-adapter.ts";
import { CAPTURE_MAX_IMAGES } from "./capture-transport.ts";
import { sourcePublication, type SourceProviderCode } from "./source-providers.ts";
import { CaptureFailure, isAbort } from "./capture-failure.ts";
import { MarketplaceDownloadError, readMarketplaceFile } from "./marketplace-download.ts";

export const SOURCE_IMAGE_HOSTS: Record<SourceProviderCode, readonly string[]> = {
  makerworld: ["makerworld.bblmw.com"],
  makerworld_cn: ["makerworld.bblmw.cn"],
  printables: ["media.printables.com", "media.prusaprinters.org"],
  thingiverse: ["cdn.thingiverse.com", "resize.thingiverse.com"],
  myminifactory: ["images.myminifactory.com", "images2.myminifactory.com", "cdn.myminifactory.com"],
  cults: ["images.cults3d.com", "files.cults3d.com", "fbi.cults3d.com"],
  thangs: ["thangs.com", "www.thangs.com"],
  crealitycloud: ["pic2-cdn.creality.com", "pic1-cdn.creality.com"],
  makeronline: ["cdn-acop.makeronline.com"],
};
export interface SourceGalleryImage {
  id: string;
  filename: string;
  url: string;
  /** Smaller version of this exact asset, on the same permitted origin. */
  previewUrl?: string;
}
type PhotoVariant = Pick<SourceGalleryImage, "url" | "previewUrl"> & { width: number };

/** Runs in the page. Returns only image URLs from the publication gallery, never page state. */
export function readSourceGalleryInMainWorld(provider: SourceProviderCode): string[] {
  const bounded = (urls: string[]) =>
    [...new Set(urls.filter((url) => url && url.length <= 4096))].slice(0, 129);
  if (provider === "cults") {
    // The full slideshow keeps unopened originals in data-src. Structured
    // metadata would repeat its first photo as a separate resized preview.
    const slides = document.querySelectorAll<HTMLImageElement>(
      ".product__pane dialog.slides .slides__slide__image img",
    );
    if (slides.length) {
      return bounded(
        Array.from(slides)
          .slice(0, 129)
          .map((image) => image.dataset.src || image.currentSrc || image.src),
      );
    }
  }
  const selectors: Record<SourceProviderCode, string> = {
    makerworld: ".swiper-fade .swiper-slide img",
    makerworld_cn: ".swiper-fade .swiper-slide img",
    printables: '[class*="model-detail"] [class*="gallery"] img, [class*="model-gallery"] img',
    thingiverse: '[class*="CarouselThumbnails__carouselThumb"] img',
    myminifactory: '.slick-slide:not(.slick-cloned) img[alt$=" image"]',
    cults: '[data-controller~="gallery"] img, .creation-gallery img',
    // Recommendation cards reuse the carousel. Each slide also includes an author avatar.
    thangs:
      '[class*="ImageViewer_Images"] [class*="ModelImageCarousel_Slide"] img[class*="ModelThumbnail_img"]',
    // Large slides load as the visitor pages through them. The rail lists the other views.
    crealitycloud:
      ".model-gallery .swiper-cover .cover img.normal, .model-gallery .swiper-thumb img.normal",
    makeronline: ".swiper-banner img, .swiper .item .template-image-default img",
  };
  const values = Array.from(document.querySelectorAll<HTMLImageElement>(selectors[provider]))
    .slice(0, 128)
    .map((image) => image.currentSrc || image.src);
  // MyMiniFactory sometimes leaves older uploads in structured metadata.
  // Use it to upgrade a visible slide's resolution, not to revive past photos.
  const assetPath = (url: string) => url.split("/plain/").pop()?.split("?")[0];
  const visiblePhotos =
    provider === "myminifactory" && values.length ? new Set(values.map(assetPath)) : null;
  // Only top-level publication objects: do not traverse recommendations, authors or reviews.
  for (const script of Array.from(
    document.querySelectorAll('script[type="application/ld+json"]'),
  ).slice(0, 8)) {
    const text = script.textContent ?? "";
    if (text.length > 256_000) continue;
    try {
      const parsed = JSON.parse(text);
      const records = Array.isArray(parsed) ? parsed : (parsed?.["@graph"] ?? [parsed]);
      if (!Array.isArray(records)) continue;
      for (const record of records.slice(0, 32)) {
        if (!record || !["Product", "3DModel", "CreativeWork"].includes(record["@type"])) continue;
        if (
          typeof record.url === "string" &&
          new URL(record.url, location.href).pathname.replace(/\/files\/?$/, "") !==
            location.pathname.replace(/\/files\/?$/, "")
        )
          continue;
        for (const value of [record.image].flat().slice(0, 128)) {
          const url = typeof value === "string" ? value : (value?.contentUrl ?? value?.url);
          if (typeof url !== "string" || (visiblePhotos && !visiblePhotos.has(assetPath(url))))
            continue;
          values.push(url);
        }
      }
    } catch {
      /* Malformed publication metadata is not a gallery. */
    }
  }
  if (values.length === 0) {
    const hero = document.querySelector<HTMLMetaElement>('meta[property="og:image"]')?.content;
    if (hero) values.push(hero);
  }
  return bounded(values);
}

/** Validate again in extension context. URL identities are hashed before persistence. */
export async function sourceGallery(pageUrl: string, raw: unknown): Promise<SourceGalleryImage[]> {
  const publication = sourcePublication(pageUrl);
  if (!publication || !Array.isArray(raw) || raw.length > 129)
    throw new Error("Invalid publication gallery.");
  const unique = new Map<string, PhotoVariant>();
  for (const value of raw) {
    if (typeof value !== "string" || value.length > 4096) continue;
    let url: URL;
    try {
      url = new URL(value, pageUrl);
    } catch {
      continue;
    }
    if (
      url.protocol !== "https:" ||
      url.port ||
      url.username ||
      url.password ||
      url.hash ||
      !SOURCE_IMAGE_HOSTS[publication.code].includes(url.hostname)
    )
      continue;
    // Thingiverse's resize service wraps the original CDN image (as `url`, formerly `src`).
    // Keep that original once; a resize URL without one has no image identity of its own.
    if (url.hostname === "resize.thingiverse.com") {
      const original = url.searchParams.get("url") ?? url.searchParams.get("src");
      let candidate: URL;
      try {
        candidate = new URL(original ?? "");
      } catch {
        continue;
      }
      if (
        candidate.protocol !== "https:" ||
        candidate.hostname !== "cdn.thingiverse.com" ||
        candidate.port ||
        candidate.username ||
        candidate.password ||
        candidate.hash
      )
        continue;
      url = candidate;
    }
    let identity = `${url.origin}${url.pathname}`;
    let width = 0;
    if (publication.code === "myminifactory") {
      // The slider and structured metadata resize the same asset. Keep the larger
      // published URL at its original position, without fetching the embedded URL.
      const photo =
        /^\/insecure\/rt:fill-down\/w:(\d{1,5})\/h:\d{1,5}\/el:1\/plain\/(https:\/\/assets\.myminifactory\.com\/object-images\/.+)$/.exec(
          url.pathname,
        );
      if (photo) {
        identity = photo[2];
        width = Number(photo[1]);
      }
    }
    if (publication.code === "thangs" && url.pathname === "/_next/image") {
      const wrapped = url.searchParams.get("url");
      if (!wrapped) continue;
      try {
        const original = new URL(wrapped, url.origin);
        if (
          original.protocol !== "https:" ||
          original.username ||
          original.password ||
          original.port
        )
          continue;
        // Keep requests on the approved provider image proxy; hash only the source identity.
        identity += `?url=${original.origin}${original.pathname}`;
      } catch {
        continue;
      }
    }
    const previous = unique.get(identity);
    if (!previous || previous.width < width) {
      const current: PhotoVariant = { url: url.href, width };
      if (previous?.width && new URL(previous.url).origin === url.origin)
        current.previewUrl = previous.previewUrl ?? previous.url;
      unique.set(identity, current);
    } else if (width > 0 && width < previous.width && new URL(previous.url).origin === url.origin) {
      previous.previewUrl ??= url.href;
    }
  }
  if (unique.size > CAPTURE_MAX_IMAGES)
    throw new Error(
      `This publication has more than ${CAPTURE_MAX_IMAGES} images. Choose a smaller gallery before capturing.`,
    );
  return Promise.all(
    [...unique].map(async ([identity, { width: _width, ...photo }], index) => {
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(identity));
      return {
        id: [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join(""),
        filename: `source-image-${index + 1}`,
        ...photo,
      };
    }),
  );
}

const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
const MAX_IMAGE_PIXELS = 25_000_000;

function galleryFailure(message: string) {
  // The model may already be staged. A photo failure must not replace the
  // selection with a prompt to attach an unrelated model file.
  return new CaptureFailure("capture_gallery_failed", message, "retry");
}

/** Some CDNs serve AVIF at JPEG URLs. Older servers accept lossless PNG. */
async function avifToPng(file: Blob, signal?: AbortSignal): Promise<Blob> {
  signal?.throwIfAborted();
  const image = await createImageBitmap(file);
  try {
    signal?.throwIfAborted();
    if (image.width * image.height > MAX_IMAGE_PIXELS)
      throw galleryFailure("A gallery image exceeds 25 megapixels.");
    const canvas = new OffscreenCanvas(image.width, image.height);
    const context = canvas.getContext("2d");
    if (!context) throw galleryFailure("This browser cannot convert an AVIF gallery image.");
    context.drawImage(image, 0, 0);
    const png = await canvas.convertToBlob({ type: "image/png" });
    signal?.throwIfAborted();
    if (png.size > MAX_IMAGE_BYTES)
      throw galleryFailure("A converted gallery image exceeds 15 MiB.");
    return png;
  } finally {
    image.close();
  }
}

export async function downloadSourceImage(
  image: SourceGalleryImage,
  signal?: AbortSignal,
  fetchImpl: typeof fetch = fetch,
) {
  try {
    const request = (url: string) =>
      fetchImpl(url, { credentials: "omit", redirect: "error", signal });
    let response = await request(image.url);
    // The resized original can be missing while the publication's slide works.
    // Do not retry access refusals or switch to another gallery entry.
    if (image.previewUrl && [404, 410, 500, 502, 503, 504].includes(response.status)) {
      await response.body?.cancel();
      signal?.throwIfAborted();
      response = await request(image.previewUrl);
    }
    if (!response.ok) {
      await response.body?.cancel();
      throw galleryFailure(
        `A gallery image could not be downloaded (${response.status}). Retry with the same files and images to resume.`,
      );
    }
    const mediaType = response.headers.get("Content-Type")?.split(";")[0]?.trim().toLowerCase();
    if (
      !mediaType ||
      !["image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"].includes(mediaType)
    ) {
      await response.body?.cancel();
      throw galleryFailure(
        "The provider did not return a supported gallery image. Refresh the gallery and try again.",
      );
    }
    const file = await readMarketplaceFile(
      response,
      { id: image.id, filename: image.filename, fileType: "other" },
      "Gallery image",
      signal,
      undefined,
      MAX_IMAGE_BYTES,
    );
    if (mediaType !== "image/avif") return { ...file, mediaType };
    return { ...file, file: await avifToPng(file.file, signal), mediaType: "image/png" };
  } catch (error) {
    signal?.throwIfAborted();
    if (isAbort(error)) throw error;
    if (error instanceof MarketplaceDownloadError) throw galleryFailure(error.message);
    if (error instanceof CaptureFailure) throw error;
    throw galleryFailure(
      "A gallery image could not be read. Retry with the same files and images to resume.",
    );
  }
}

/** Older publications keep images under their numeric id, newer ones under a UUID folder. */
function printablesImageFolder(filePath: string, itemId: string) {
  const folder = /^media\/prints\/([^/]+)\/images\//.exec(filePath)?.[1];
  return (
    folder === itemId ||
    (folder !== undefined &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(folder))
  );
}

/** Printables publishes the complete image list separately from its lazy page thumbnails. */
export async function readPrintablesGallery(
  pageUrl: string,
  signal?: AbortSignal,
  fetchImpl: typeof fetch = fetch,
): Promise<SourceGalleryImage[]> {
  const publication = sourcePublication(pageUrl);
  if (publication?.code !== "printables") throw new Error("Invalid Printables publication.");
  const response = await fetchImpl("https://api.printables.com/graphql/", {
    method: "POST",
    credentials: "omit",
    redirect: "error",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      query: "query ($id: ID!) { print(id: $id) { id images { filePath } } }",
      variables: { id: publication.itemId },
    }),
  });
  if (!response.ok) throw new Error("Printables gallery is unavailable.");
  const raw: unknown = JSON.parse(await readBoundedMetadataResponse(response, 256 * 1024, signal));
  if (
    !raw ||
    typeof raw !== "object" ||
    "errors" in raw ||
    !("data" in raw) ||
    !raw.data ||
    typeof raw.data !== "object" ||
    !("print" in raw.data) ||
    !raw.data.print ||
    typeof raw.data.print !== "object"
  )
    throw new Error("Printables gallery response changed.");
  const item = raw.data.print;
  if (
    !("id" in item) ||
    String(item.id) !== publication.itemId ||
    !("images" in item) ||
    !Array.isArray(item.images) ||
    item.images.length > CAPTURE_MAX_IMAGES
  )
    throw new Error(`Printables gallery response changed or exceeds ${CAPTURE_MAX_IMAGES} images.`);
  const urls = item.images.map((image: unknown) => {
    if (
      !image ||
      typeof image !== "object" ||
      !("filePath" in image) ||
      typeof image.filePath !== "string" ||
      image.filePath.length > 4096 ||
      !printablesImageFolder(image.filePath, publication.itemId) ||
      /[?#\\]|(?:^|\/)\.\.(?:\/|$)|%(?:2e|2f|5c)/i.test(image.filePath)
    )
      throw new Error("Printables returned an invalid image path.");
    return `https://media.printables.com/${image.filePath}`;
  });
  return sourceGallery(pageUrl, urls);
}
