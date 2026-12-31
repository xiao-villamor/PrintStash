import type { FileRead } from "@/types";

/**
 * The files of one version. Before the history has loaded, the active
 * version's files stand in so the page never shows another version's G-code.
 */
export function versionFiles(files: FileRead[], versionId: number | null): FileRead[] {
  return versionId === null ? files : files.filter((file) => file.design_version_id === versionId);
}
