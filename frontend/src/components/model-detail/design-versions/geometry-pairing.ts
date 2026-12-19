/**
 * Which part of one version is compared with which part of the other.
 *
 * A version may hold several meshes. Parts pair by name with the version
 * marks people add stripped ("bracket_v2.stl" and "bracket v3.3mf" are one
 * part), then a single leftover on each side pairs as a renamed part. Anything
 * else stays unpaired and says so: a part is never compared with a different
 * one because of upload order.
 */
import { inspectorMeshFiles } from "@/components/inspector-preview-source";
import type { FileRead } from "@/types";

export interface PartPair {
  /** Stable across renders: both file ids. */
  key: string;
  reference: FileRead | null;
  compare: FileRead | null;
}

const EXTENSION = /\.[a-z0-9]+$/i;
const COPY_MARK = /\s*\(\d+\)$/;
const VERSION_MARK = /[\s._-]*(?:v|ver|version|rev|r)[\s._-]?\d+(?:[._]\d+)*$/i;

export function partName(filename: string): string {
  let name = filename.trim().toLowerCase().replace(EXTENSION, "").replace(COPY_MARK, "");
  name = name.replace(VERSION_MARK, "");
  return name.replace(/[\s._-]+/g, " ").trim();
}

function pair(reference: FileRead | null, compare: FileRead | null): PartPair {
  return { key: `${reference?.id ?? "none"}:${compare?.id ?? "none"}`, reference, compare };
}

/** Every mesh of both versions, paired; the versions' primary parts first. */
export function pairVersionParts(
  files: readonly FileRead[],
  reference: { id: number; primary_file_id: number | null },
  compare: { id: number; primary_file_id: number | null },
): PartPair[] {
  const left = inspectorMeshFiles(files.filter((file) => file.design_version_id === reference.id));
  const right = inspectorMeshFiles(files.filter((file) => file.design_version_id === compare.id));
  const pairs: PartPair[] = [];
  const unmatched = [...right];
  const leftovers: FileRead[] = [];
  for (const file of left) {
    const name = partName(file.original_filename);
    const match = unmatched.findIndex((other) => partName(other.original_filename) === name);
    if (match === -1) leftovers.push(file);
    else pairs.push(pair(file, unmatched.splice(match, 1)[0]));
  }
  if (leftovers.length === 1 && unmatched.length === 1)
    pairs.push(pair(leftovers.pop()!, unmatched.pop()!));
  for (const file of leftovers) pairs.push(pair(file, null));
  for (const file of unmatched) pairs.push(pair(null, file));
  const primary = (entry: PartPair) =>
    entry.reference?.id === reference.primary_file_id ||
    entry.compare?.id === compare.primary_file_id
      ? 0
      : 1;
  return pairs
    .map((entry, order) => ({ entry, order }))
    .sort((a, b) => primary(a.entry) - primary(b.entry) || a.order - b.order)
    .map(({ entry }) => entry);
}
