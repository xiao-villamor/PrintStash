/** The compact mesh is a blob URL while shown, and the STL whenever it is not. */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useViewerMesh } from "../use-viewer-mesh";
import type { ViewerMeshFetcher } from "../viewer-mesh-prefetch";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

let sequence = 0;
function path(): string {
  sequence += 1;
  return `/api/v1/files/${sequence}/viewer-mesh?v=hook`;
}

describe("useViewerMesh", () => {
  it("reads the STL without a request when the read names no mesh", () => {
    const fetcher = vi.fn<ViewerMeshFetcher>();

    const view = renderHook(() => useViewerMesh(null, fetcher));

    expect(view.result.current.mesh).toEqual({ state: "absent" });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("shows the published mesh as a blob URL it releases on unmount", async () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:compact");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const fetcher = vi
      .fn<ViewerMeshFetcher>()
      .mockResolvedValue({ ready: true, blob: new Blob(["mesh"]) });
    const mesh = path();

    const view = renderHook(() => useViewerMesh(mesh, fetcher));

    expect(view.result.current.mesh).toEqual({ state: "loading" });
    await waitFor(() =>
      expect(view.result.current.mesh).toEqual({ state: "ready", url: "blob:compact" }),
    );
    view.unmount();
    expect(revoke).toHaveBeenCalledWith("blob:compact");
  });

  it("reads the STL when the server has nothing published", async () => {
    const fetcher = vi.fn<ViewerMeshFetcher>().mockResolvedValue({ ready: false });
    const mesh = path();

    const view = renderHook(() => useViewerMesh(mesh, fetcher));

    await waitFor(() => expect(view.result.current.mesh).toEqual({ state: "absent" }));
  });

  it("reads the STL for good once the mesh is abandoned", async () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:abandoned");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const fetcher = vi
      .fn<ViewerMeshFetcher>()
      .mockResolvedValue({ ready: true, blob: new Blob(["mesh"]) });
    const mesh = path();
    const view = renderHook(() => useViewerMesh(mesh, fetcher));
    await waitFor(() => expect(view.result.current.mesh.state).toBe("ready"));

    act(() => view.result.current.abandon());

    expect(view.result.current.mesh).toEqual({ state: "absent" });
    expect(revoke).toHaveBeenCalledWith("blob:abandoned");
  });
});
