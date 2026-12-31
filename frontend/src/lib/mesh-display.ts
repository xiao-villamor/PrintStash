import { useCallback, useRef, useState } from "react";
import type { STLViewerControls, ViewerDisplayMode } from "@/components/stl-viewer";

/** The file types a browser can show in 3D. */
export const MESH_TYPES: ReadonlySet<string> = new Set([
  "stl",
  "3mf",
  "obj",
  "glb",
  "gltf",
  "ply",
  "3dm",
  "fbx",
  "step",
]);

export const previewButtonClass =
  "flex-1 px-2 aria-pressed:bg-accent aria-pressed:text-accent-foreground max-xl:min-h-11 pointer-coarse:min-h-11";

export type MeshDisplay = ReturnType<typeof useMeshDisplay>;

/** How a shared mesh is shown. Its toolbar writes it and its viewer reads it. */
export function useMeshDisplay() {
  const [mode, setMode] = useState<ViewerDisplayMode>("solid");
  const [showGrid, setShowGrid] = useState(true);
  const viewer = useRef<STLViewerControls | null>(null);
  const onViewerReady = useCallback((controls: STLViewerControls | null) => {
    viewer.current = controls;
  }, []);
  const fit = useCallback(() => viewer.current?.fit(), []);
  return { mode, setMode, showGrid, setShowGrid, onViewerReady, fit };
}
