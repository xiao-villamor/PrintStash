/**
 * Download compact viewer meshes once, as early as a page knows it needs one.
 *
 * The viewer chunk carries three.js, which on a phone takes longer to arrive
 * than the mesh itself. A page that knows which mesh it will show starts the
 * download alongside the chunk, and the viewer shares that download instead of
 * starting its own. A mesh URL names its version, so the bytes never change:
 * the last few are kept, and returning to a Model shows it without a request.
 * Downloads belong to the session that started them, so a sign-in as another
 * account never receives the previous account's bytes.
 */
import { getDerivedBlob, type DerivedBlob } from "@/lib/api/request";
import { getSessionVersion } from "@/lib/session-transport";

export type ViewerMeshFetcher = (path: string, signal?: AbortSignal) => Promise<DerivedBlob>;

/** A page shows one or two meshes at a time; the least recent beyond this drop. */
export const RETAINED_VIEWER_MESHES = 4;
const downloads = new Map<string, Promise<DerivedBlob>>();

/** The shared download of `path`, started now if no current one exists. */
export function viewerMeshDownload(
  path: string,
  fetcher: ViewerMeshFetcher = getDerivedBlob,
): Promise<DerivedBlob> {
  const name = `${getSessionVersion()}:${path}`;
  const current = downloads.get(name);
  if (current !== undefined) {
    downloads.delete(name);
    downloads.set(name, current);
    return current;
  }
  const download = fetcher(path);
  // Only a published mesh is kept. A failure stays the caller's to observe,
  // and is never reported as unhandled when the page did not wait for it.
  const forget = () => {
    if (downloads.get(name) === download) downloads.delete(name);
  };
  download.then((result) => result.ready || forget(), forget);
  downloads.set(name, download);
  for (const oldest of downloads.keys()) {
    if (downloads.size <= RETAINED_VIEWER_MESHES) break;
    downloads.delete(oldest);
  }
  return download;
}

/** Start the download of a mesh the page is about to show. */
export function prefetchViewerMesh(path: string, fetcher?: ViewerMeshFetcher): void {
  void viewerMeshDownload(path, fetcher).catch(() => {});
}
