/** A screen starts a preview's compact mesh before the viewer renders, and the viewer reuses it. */
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { preloadMeshPreview } from "@/components/stl-viewer-preload";
import type { DerivedBlob } from "@/lib/api/request";
import { viewerMeshDownload } from "@/lib/viewer-mesh-prefetch";

const published: DerivedBlob = { ready: true, blob: new Blob([new Uint8Array(4)]) };

describe("preloadMeshPreview", () => {
  it("downloads no mesh when the preview names none", () => {
    const fetcher = vi.fn<(path: string) => Promise<DerivedBlob>>();

    preloadMeshPreview(null, fetcher);

    expect(fetcher).not.toHaveBeenCalled();
  });

  it("starts the compact mesh the viewer then reads without a second request", async () => {
    const path = "/api/v1/files/5/viewer-mesh?v=preload";
    const fetcher = vi.fn<(path: string) => Promise<DerivedBlob>>(async () => published);

    preloadMeshPreview(path, fetcher);

    expect(fetcher).toHaveBeenCalledExactlyOnceWith(path);
    await expect(viewerMeshDownload(path, fetcher)).resolves.toBe(published);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
