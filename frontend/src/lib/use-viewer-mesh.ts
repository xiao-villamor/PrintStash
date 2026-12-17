/**
 * The compact mesh the server derived for the viewer, as a blob URL.
 *
 * A Model read names a compact mesh only once it is published, so it needs no
 * preparation polling. When it cannot be read after all (its object was
 * repaired away, or the bytes do not decode), the viewer abandons it and reads
 * the STL, which every mesh Artifact keeps serving.
 */
import { useCallback, useEffect, useState } from "react";
import { getDerivedBlob } from "@/lib/api/request";
import { viewerMeshDownload, type ViewerMeshFetcher } from "@/lib/viewer-mesh-prefetch";

export type ViewerMesh =
  /** No compact mesh: read the STL. */
  { state: "absent" } | { state: "loading" } | { state: "ready"; url: string };

/** The mesh to show, and how to give it up for the STL. */
export interface ViewerMeshSource {
  mesh: ViewerMesh;
  abandon: () => void;
}

interface Settled {
  path: string;
  fetcher: ViewerMeshFetcher;
  mesh: Exclude<ViewerMesh, { state: "loading" }>;
}

export function useViewerMesh(
  path: string | null,
  fetcher: ViewerMeshFetcher = getDerivedBlob,
): ViewerMeshSource {
  const [abandoned, setAbandoned] = useState<string | null>(null);
  const [settled, setSettled] = useState<Settled | null>(null);
  const active = path !== null && abandoned !== path;
  useEffect(() => {
    if (!active) return;
    let current = true;
    let blobUrl: string | undefined;
    const settle = (mesh: Settled["mesh"]) => {
      if (current) setSettled({ path, fetcher, mesh });
    };
    viewerMeshDownload(path, fetcher).then(
      (download) => {
        if (!current) return;
        if (!download.ready) return settle({ state: "absent" });
        blobUrl = URL.createObjectURL(download.blob);
        settle({ state: "ready", url: blobUrl });
      },
      () => settle({ state: "absent" }),
    );
    return () => {
      current = false;
      if (blobUrl !== undefined) URL.revokeObjectURL(blobUrl);
    };
  }, [active, path, fetcher]);
  const abandon = useCallback(() => setAbandoned(path), [path]);
  if (!active) return { mesh: { state: "absent" }, abandon };
  if (settled === null || settled.path !== path || settled.fetcher !== fetcher)
    return { mesh: { state: "loading" }, abandon };
  return { mesh: settled.mesh, abandon };
}
