import { useEffect, useState } from "react";
import type { getDerivedBlob } from "@/lib/api/request";
import { useParsedStl, type ParsedStl } from "@/lib/use-parsed-stl";
import { useStlPreview, type StlPreview } from "@/lib/use-stl-preview";
import { useViewerMesh } from "@/lib/use-viewer-mesh";

export interface MeshSource {
  preview: StlPreview;
  parsed: ParsedStl;
  parseFailed: boolean;
}

export function useMeshSource(
  url: string | null,
  meshUrl: string | null,
  modelId?: number,
  previewFetcher?: typeof getDerivedBlob,
): MeshSource {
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
