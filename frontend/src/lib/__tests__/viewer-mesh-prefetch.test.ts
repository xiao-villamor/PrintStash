/**
 * A compact mesh downloads once per session, however early it is asked for,
 * and the last few stay in memory for a return visit.
 */
import { describe, expect, it, vi } from "vitest";
import type { DerivedBlob } from "@/lib/api/request";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import {
  RETAINED_VIEWER_MESHES,
  prefetchViewerMesh,
  viewerMeshDownload,
  type ViewerMeshFetcher,
} from "../viewer-mesh-prefetch";

const published: DerivedBlob = { ready: true, blob: new Blob(["mesh"]) };

let sequence = 0;
/** A path no other test has downloaded. */
function path(): string {
  sequence += 1;
  return `/api/v1/files/${sequence}/viewer-mesh?v=abc`;
}

describe("viewerMeshDownload", () => {
  it("shares the page's early download with the viewer", async () => {
    const fetcher = vi.fn<ViewerMeshFetcher>().mockResolvedValue(published);
    const mesh = path();

    prefetchViewerMesh(mesh, fetcher);
    const viewer = await viewerMeshDownload(mesh, fetcher);

    expect(viewer).toBe(published);
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("keeps the most recent meshes for a return visit", async () => {
    const fetcher = vi.fn<ViewerMeshFetcher>().mockResolvedValue(published);
    const first = path();
    await viewerMeshDownload(first, fetcher);
    for (let other = 1; other < RETAINED_VIEWER_MESHES; other += 1)
      await viewerMeshDownload(path(), fetcher);

    await viewerMeshDownload(first, fetcher);
    expect(fetcher).toHaveBeenCalledTimes(RETAINED_VIEWER_MESHES);

    // Revisiting `first` made it the most recent, so the next one drops another.
    await viewerMeshDownload(path(), fetcher);
    await viewerMeshDownload(first, fetcher);
    expect(fetcher).toHaveBeenCalledTimes(RETAINED_VIEWER_MESHES + 1);
  });

  it("drops the least recent mesh beyond the limit", async () => {
    const fetcher = vi.fn<ViewerMeshFetcher>().mockResolvedValue(published);
    const first = path();
    await viewerMeshDownload(first, fetcher);
    for (let other = 0; other < RETAINED_VIEWER_MESHES; other += 1)
      await viewerMeshDownload(path(), fetcher);

    await viewerMeshDownload(first, fetcher);

    expect(fetcher).toHaveBeenCalledTimes(RETAINED_VIEWER_MESHES + 2);
  });

  it("never gives another session the previous session's bytes", async () => {
    const fetcher = vi.fn<ViewerMeshFetcher>().mockResolvedValue(published);
    const mesh = path();
    await viewerMeshDownload(mesh, fetcher);

    retirePrivateSessionScope();
    await viewerMeshDownload(mesh, fetcher);

    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("asks again after a failure, and reports an unclaimed one to nobody", async () => {
    const failure = new Error("offline");
    const fetcher = vi
      .fn<ViewerMeshFetcher>()
      .mockRejectedValueOnce(failure)
      .mockResolvedValue(published);
    const unhandled = vi.fn<() => void>();
    process.on("unhandledRejection", unhandled);
    const mesh = path();

    prefetchViewerMesh(mesh, fetcher);
    await expect(viewerMeshDownload(mesh, fetcher)).rejects.toBe(failure);
    await expect(viewerMeshDownload(mesh, fetcher)).resolves.toBe(published);

    process.off("unhandledRejection", unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });

  it("asks again when the server has nothing published", async () => {
    const fetcher = vi
      .fn<ViewerMeshFetcher>()
      .mockResolvedValueOnce({ ready: false })
      .mockResolvedValue(published);
    const mesh = path();

    await expect(viewerMeshDownload(mesh, fetcher)).resolves.toEqual({ ready: false });
    await expect(viewerMeshDownload(mesh, fetcher)).resolves.toBe(published);
  });
});
