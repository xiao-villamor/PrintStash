/**
 * The geometry of one mesh Artifact, from the best bytes available.
 *
 * The compact mesh the server derived is read first. Without one, or when its
 * bytes do not decode, the STL every mesh Artifact serves is read instead,
 * waiting for its preparation when the source is not an STL. Compact bytes
 * that do not decode are the server's mistake, not the Artifact's, so they
 * never report the file unreadable.
 */
import { useEffect, useState } from "react";
import type { getDerivedBlob } from "@/lib/api/request";
import { useParsedStl, type ParsedStl } from "@/lib/use-parsed-stl";
import { useStlPreview, type StlPreview } from "@/lib/use-stl-preview";
import { useViewerMesh } from "@/lib/use-viewer-mesh";

export interface MeshSource {
  /** The bytes being read, or why they cannot be. */
  preview: StlPreview;
  parsed: ParsedStl;
  /** The bytes were read but are not a mesh. */
  parseFailed: boolean;
}

export function useMeshSource(
  url: string | null,
  meshUrl: string | null,
  modelId?: number,
  previewFetcher?: typeof getDerivedBlob,
): MeshSource {
  // A mesh derived while the STL is on screen waits for the next visit: the
  // read refreshes when it is published, and the view must not reload then.
  const [source, setSource] = useState({ url, meshUrl });
  if (source.url !== url) setSource({ url, meshUrl });
  const compact = useViewerMesh(source.url === url ? source.meshUrl : meshUrl, previewFetcher);
  const stlPreview = useStlPreview(
    compact.mesh.state === "absent" ? url : null,
    modelId,
    previewFetcher,
  );
  const preview: StlPreview =
    compact.mesh.state === "absent"
      ? stlPreview
      : compact.mesh.state === "ready"
        ? { state: "ready", url: compact.mesh.url }
        : { state: "pending" };
  const parsed = useParsedStl(
    preview.state === "ready"
      ? { url: preview.url, format: compact.mesh.state === "ready" ? "viewer-mesh" : "stl" }
      : null,
  );
  const compactUnreadable = compact.mesh.state === "ready" && parsed.state === "failed";
  const { abandon } = compact;
  useEffect(() => {
    if (compactUnreadable) abandon();
  }, [compactUnreadable, abandon]);
  return { preview, parsed, parseFailed: parsed.state === "failed" && !compactUnreadable };
}
