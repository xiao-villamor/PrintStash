import { inspectorMeshFiles } from "@/components/inspector-preview-source";
import type { FileRead } from "@/types";

export interface PartPair {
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

/** Two parts a person matched by hand, in either order. */
export type PartLink = readonly [number, number];

/** The same for a pair and its swap, so a choice outlives trading the sides. */
export function pairKey(...ids: number[]): string {
  return ids.sort((a, b) => a - b).join(":");
}

function pair(reference: FileRead | null, compare: FileRead | null): PartPair {
  const ids = [reference, compare].flatMap((file) => (file ? [file.id] : []));
  return { key: pairKey(...ids), reference, compare };
}

export function linkParts(links: readonly PartLink[], link: PartLink): PartLink[] {
  return [...links.filter((other) => !other.some((id) => link.includes(id))), link];
}

export function versionMeshes(files: readonly FileRead[], versionId: number): FileRead[] {
  return inspectorMeshFiles(files.filter((file) => file.design_version_id === versionId));
}

/** Every mesh of both versions, paired by hand or by name; the versions' primary parts first. */
export function pairVersionParts(
  files: readonly FileRead[],
  reference: { id: number; primary_file_id: number | null },
  compare: { id: number; primary_file_id: number | null },
  links: readonly PartLink[] = [],
): PartPair[] {
  const left = versionMeshes(files, reference.id);
  const unmatched = versionMeshes(files, compare.id);
  const pairs: PartPair[] = [];
  for (const link of links) {
    const from = left.findIndex((file) => link.includes(file.id));
    const to = unmatched.findIndex((file) => link.includes(file.id));
    if (from >= 0 && to >= 0) pairs.push(pair(left.splice(from, 1)[0], unmatched.splice(to, 1)[0]));
  }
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
