/**
 * The 3D viewer, loaded on demand, and the way to start it before it renders.
 *
 * The viewer chunk carries three.js, the largest download a Model preview
 * makes. Left to itself, its code starts when the viewer first renders and its
 * compact mesh only once that code has run. A screen that knows it will show
 * a 3D preview starts both together as soon as it knows, and the viewer then
 * finds its code and its mesh already on the way.
 */
import { lazy } from "react";
import { prefetchViewerMesh, type ViewerMeshFetcher } from "@/lib/viewer-mesh-prefetch";

const loadViewer = () => import("@/components/stl-viewer");

export const STLViewer = lazy(() => loadViewer().then((module) => ({ default: module.STLViewer })));

/**
 * Start the viewer's code and, when the preview names one, its compact mesh.
 * Pass a mesh only when the preview will load without being asked.
 */
export function preloadMeshPreview(meshUrl: string | null, fetcher?: ViewerMeshFetcher): void {
  // A chunk that fails here fails again where the viewer renders, which reports it.
  void loadViewer().catch(() => {});
  if (meshUrl !== null) prefetchViewerMesh(meshUrl, fetcher);
}
