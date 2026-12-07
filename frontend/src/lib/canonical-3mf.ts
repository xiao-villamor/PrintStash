/** Download an STL or 3MF Artifact as a compact canonical 3MF. */
import { uiText } from "@/lib/locale";
import {
  downloadOnDemand,
  type DownloadOutcome,
  type OnDemandDownload,
} from "@/lib/on-demand-download";
import type { FileRead } from "@/types";

/** The Artifact types the canonical writer reads. */
export const CANONICAL_3MF_TYPES: ReadonlySet<FileRead["file_type"]> = new Set(["stl", "3mf"]);

export type Canonical3mfOutcome = DownloadOutcome;

/** `part.stl` → `part.3mf`, as the server names the package. */
export function canonical3mfFilename(originalFilename: string): string {
  const dot = originalFilename.lastIndexOf(".");
  return `${dot > 0 ? originalFilename.slice(0, dot) : originalFilename}.3mf`;
}

/**
 * Wait for the package and save it. Resolves with why nothing was saved when
 * the server refused or is still preparing; rejects on any other API error.
 */
export function downloadCanonical3mf(
  fileId: number,
  originalFilename: string,
  io: OnDemandDownload = {},
): Promise<Canonical3mfOutcome> {
  return downloadOnDemand(
    `/api/v1/files/${fileId}/canonical-3mf`,
    canonical3mfFilename(originalFilename),
    uiText("The compact 3MF is still being prepared. Try again in a few minutes."),
    io,
  );
}
