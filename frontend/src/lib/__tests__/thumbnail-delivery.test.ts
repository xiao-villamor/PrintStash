/** Protected thumbnails load as plain images; only archive previews keep the serialized lease. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearLogin, retirePrivateSessionScope, storeLogin } from "@/lib/auth-store";
import {
  markThumbnailPresented,
  preloadThumbnail,
  thumbnailDelivery,
  wasThumbnailPresented,
} from "@/lib/thumbnail-delivery";

/** Images created by a preload, with control over when their decode settles. */
function capturePreloads() {
  const images: { image: HTMLImageElement; decoded: PromiseWithResolvers<void> }[] = [];
  const create = document.createElement.bind(document);
  vi.stubGlobal(
    "Image",
    class {
      constructor() {
        const image = create("img");
        const decoded = Promise.withResolvers<void>();
        Object.defineProperty(image, "decode", { value: () => decoded.promise });
        images.push({ image, decoded });
        return image;
      }
    },
  );
  return images;
}

afterEach(() => {
  clearLogin();
  retirePrivateSessionScope();
  vi.unstubAllGlobals();
});

describe("thumbnailDelivery", () => {
  it("lets the browser load a protected thumbnail directly", () => {
    expect(thumbnailDelivery("/api/v1/files/1/thumbnail?v=2")).toEqual({
      kind: "direct",
      url: "/api/v1/files/1/thumbnail?v=2",
    });
  });
  it("scopes a versioned thumbnail to the signed-in account so the browser may keep it", () => {
    storeLogin("", { id: 7, username: "owner", email: null, is_superuser: false });
    expect(thumbnailDelivery("/api/v1/files/1/thumbnail?v=2")).toEqual({
      kind: "direct",
      url: "/api/v1/files/1/thumbnail?v=2&account=7",
    });
    storeLogin("", { id: 9, username: "next", email: null, is_superuser: false });
    expect(thumbnailDelivery("/api/v1/files/1/thumbnail?v=2")).toEqual({
      kind: "direct",
      url: "/api/v1/files/1/thumbnail?v=2&account=9",
    });
  });
  it("leaves an unversioned thumbnail unscoped", () => {
    storeLogin("", { id: 7, username: "owner", email: null, is_superuser: false });
    expect(thumbnailDelivery("/api/v1/files/1/thumbnail")).toEqual({
      kind: "direct",
      url: "/api/v1/files/1/thumbnail",
    });
  });
  it("leases an archive preview the server reads one at a time", () => {
    expect(thumbnailDelivery("/api/v1/files/1/archive-images/0")).toEqual({
      kind: "leased",
      path: "/api/v1/files/1/archive-images/0",
    });
  });
  it("keeps an external cover outside the session", () => {
    expect(thumbnailDelivery("https://example.test/cover.png")).toEqual({
      kind: "external",
      url: "https://example.test/cover.png",
    });
  });
});

describe("presented thumbnails", () => {
  it("forgets what it presented when the session changes", () => {
    markThumbnailPresented("/presented/a");
    expect(wasThumbnailPresented("/presented/a")).toBe(true);
    retirePrivateSessionScope();
    expect(wasThumbnailPresented("/presented/a")).toBe(false);
  });
  it("drops the oldest entries past its bound", () => {
    for (let index = 0; index <= 2000; index += 1) markThumbnailPresented(`/bound/${index}`);
    expect(wasThumbnailPresented("/bound/0")).toBe(false);
    expect(wasThumbnailPresented("/bound/2000")).toBe(true);
  });
});

describe("preloadThumbnail", () => {
  it("remembers a direct thumbnail preloaded at high priority once decoded", async () => {
    const images = capturePreloads();
    preloadThumbnail("/api/v1/files/7/thumbnail", new AbortController().signal);
    expect(images).toHaveLength(1);
    expect(images[0].image.getAttribute("src")).toBe("/api/v1/files/7/thumbnail");
    expect(images[0].image.fetchPriority).toBe("high");
    images[0].decoded.resolve();
    await vi.waitFor(() => expect(wasThumbnailPresented("/api/v1/files/7/thumbnail")).toBe(true));
  });
  it("cancels a preload whose page read was abandoned", async () => {
    const images = capturePreloads();
    const reader = new AbortController();
    preloadThumbnail("/api/v1/files/8/thumbnail", reader.signal);
    reader.abort();
    expect(images[0].image.hasAttribute("src")).toBe(false);
    images[0].decoded.reject(new Error("aborted"));
    await Promise.resolve();
    expect(wasThumbnailPresented("/api/v1/files/8/thumbnail")).toBe(false);
  });
  it("does not remember bytes decoded for a previous session", async () => {
    const images = capturePreloads();
    preloadThumbnail("/api/v1/files/9/thumbnail", new AbortController().signal);
    retirePrivateSessionScope();
    images[0].decoded.resolve();
    await Promise.resolve();
    await Promise.resolve();
    expect(wasThumbnailPresented("/api/v1/files/9/thumbnail")).toBe(false);
  });
  it("preloads neither archive previews nor external covers", () => {
    const images = capturePreloads();
    preloadThumbnail("/api/v1/files/1/archive-images/0", new AbortController().signal);
    preloadThumbnail("https://example.test/cover.png", new AbortController().signal);
    expect(images).toHaveLength(0);
  });
});
