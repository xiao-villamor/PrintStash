import type { BulkItem } from "@/lib/bulk-upload";

export type UploadMode = "files" | "bulk" | "zip";

/**
 * The open-time props the modal seeds its form from: files or bulk items handed
 * over by a drag-and-drop on the vault grid, plus the tab they belong on.
 */
export interface UploadSeed {
  preloadFiles: File[] | null;
  preloadItems: BulkItem[] | null;
  initialMode: UploadMode | null;
}

function samePreload<T>(applied: T[] | null, next: T[] | null): boolean {
  return applied === next || ((applied?.length ?? 0) === 0 && (next?.length ?? 0) === 0);
}

export function sameSeed(applied: UploadSeed | null, next: UploadSeed): boolean {
  return (
    applied !== null &&
    applied.initialMode === next.initialMode &&
    samePreload(applied.preloadFiles, next.preloadFiles) &&
    samePreload(applied.preloadItems, next.preloadItems)
  );
}
