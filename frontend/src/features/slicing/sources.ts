import type { FileRead } from "@/types";
import type { SliceObject, SliceStatus } from "@/types/slicing";
import { ApiError } from "@/lib/errors";
import { readSliceModel, readSliceSource } from "@/lib/api/slicing";
import { parseStl } from "@/lib/stl-parser";
import {
  atPose,
  maxObjects,
  maxTriangles,
  origin,
  validPose,
  type MeshSource,
  type Piece,
} from "./placement";
import { maxPlates } from "./plate-book";

const localLimit = 50 * 1024 * 1024;
export const plateLimit = 84 + 50 * maxTriangles;

function invalidSource() {
  return new ApiError(422, "slicing_invalid_source", "");
}

export async function inspectSource(blob: Blob, limit: number) {
  if (blob.size < 84 || blob.size > limit) throw invalidSource();
  const header = await blob.slice(0, 84).arrayBuffer();
  const count = new DataView(header).getUint32(80, true);
  if (count > 0 && count <= maxTriangles && 84 + 50 * count === blob.size) return;
  const prefix = new TextDecoder().decode(header.slice(0, 9));
  if (!prefix.trimStart().startsWith("solid") || new Uint8Array(header).includes(0))
    throw invalidSource();
}

async function parseSource(
  name: string,
  blob: Blob,
  file: File | null,
  signal: AbortSignal,
): Promise<MeshSource> {
  await inspectSource(blob, localLimit);
  signal.throwIfAborted();
  const url = URL.createObjectURL(blob);
  try {
    const bounded = AbortSignal.any([signal, AbortSignal.timeout(30_000)]);
    const { positions } = await parseStl(url, bounded, "stl");
    if (positions.length > 9 * maxTriangles) throw invalidSource();
    return { name, positions, file };
  } catch {
    signal.throwIfAborted();
    throw invalidSource();
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function localSource(file: File, signal: AbortSignal) {
  if (!file.name.toLowerCase().endsWith(".stl")) throw invalidSource();
  return parseSource(file.name, file, file, signal);
}

export function sameSource(file: FileRead, status: SliceStatus) {
  return (
    file.model_id === status.model_id &&
    file.id === status.source_file_id &&
    file.design_version_id === status.design_version_id &&
    file.model_id === status.plan.model_id &&
    file.id === status.plan.source_file_id &&
    file.design_version_id === status.plan.design_version_id &&
    file.sha256 === status.plan.source_sha256
  );
}

export async function loadPlate(file: FileRead, replay: SliceStatus | null, signal: AbortSignal) {
  if (replay && !sameSource(file, replay)) throw new ApiError(409, "slicing_stale", "");
  if (file.size_bytes > localLimit) throw invalidSource();
  const configuration = replay?.plan.configuration;
  const objects = configuration?.objects ?? [{ ...origin, source: 0 }];
  const layouts = [
    { number: configuration?.plate_number ?? 1, objects },
    ...(configuration?.other_plates ?? []),
  ];
  const extras = replay?.plan.extras ?? [];
  if (
    file.size_bytes + extras.reduce((sum, extra) => sum + extra.size_bytes, 0) > plateLimit ||
    layouts.length > maxPlates ||
    new Set(layouts.map((layout) => layout.number)).size !== layouts.length ||
    extras.length >= maxObjects ||
    layouts.some(
      ({ objects }) =>
        !objects.length ||
        objects.length > maxObjects ||
        !objects.some((item) => item.source === 0),
    )
  )
    throw invalidSource();
  const sources: MeshSource[] = [];
  let uniqueTriangles = 0;
  for (let index = 0; index <= extras.length; index++) {
    signal.throwIfAborted();
    if (!layouts.some(({ objects }) => objects.some((object) => object.source === index)))
      throw invalidSource();
    if (index > 0 && !replay) throw invalidSource();
    const blob =
      !replay || index === 0
        ? await readSliceModel(file.id, signal)
        : await readSliceSource(replay.id, index, signal);
    const name = index === 0 ? file.original_filename : extras[index - 1].filename;
    const source = await parseSource(
      name,
      blob,
      index === 0 ? null : new File([blob], name),
      signal,
    );
    uniqueTriangles += source.positions.length / 9;
    if (uniqueTriangles > maxTriangles) throw invalidSource();
    sources.push(source);
  }
  return restoreLayouts(layouts, sources);
}

export function restoreLayouts(
  layouts: { number: number; objects: SliceObject[] }[],
  sources: MeshSource[],
) {
  const measured = new Map<string, Piece>();
  return layouts.map(({ number, objects }) => {
    let triangles = 0;
    const items = objects.map(({ source, ...pose }) => {
      if (!sources[source] || !validPose(pose)) throw invalidSource();
      triangles += sources[source].positions.length / 9;
      if (triangles > maxTriangles) throw invalidSource();
      const key = [source, pose.rx, pose.ry, pose.rz, pose.scale].join(",");
      const copy = measured.get(key);
      if (copy) return { ...copy, pose };
      const piece = atPose(sources[source], pose);
      measured.set(key, piece);
      return piece;
    });
    return { number, items };
  });
}

export function projectFits(plates: Piece[][], sourceBytes: number) {
  const unique = new Set<MeshSource>();
  let triangles = 0;
  let bytes = sourceBytes;
  for (const items of plates) {
    for (const { source } of items) {
      if (unique.has(source)) continue;
      unique.add(source);
      triangles += source.positions.length / 9;
      bytes += source.file?.size ?? 0;
      if (unique.size > maxObjects || triangles > maxTriangles || bytes > plateLimit) return false;
    }
  }
  return true;
}
