import type { FileRead } from "@/types";
import type { ProjectDescription, SliceObject, SliceStatus } from "@/types/slicing";
import { ApiError } from "@/lib/errors";
import { sha256Blob } from "@/lib/artifact-upload";
import { readSliceModel, readSliceSource, readSliceProject } from "@/lib/api/slicing";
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
import { maxPlates, type LoadedPlate } from "./plate-book";
import { validOptions } from "./part-options";

const localLimit = 50 * 1024 * 1024;
export const plateLimit = 84 + 50 * maxTriangles;

function invalidSource() {
  return new ApiError(422, "slicing_invalid_source", "");
}

async function requirePlainFaces(blob: Blob, header: ArrayBuffer, signal?: AbortSignal) {
  function unsupported() {
    return new ApiError(422, "slicing_unsupported_color", "");
  }

  const metadata = new TextDecoder().decode(header.slice(0, 80)).toUpperCase();
  if (metadata.includes("COLOR=") || metadata.includes("MATERIAL=")) throw unsupported();
  const chunkSize = 65536 * 50;
  for (let start = 84; start < blob.size; start += chunkSize) {
    signal?.throwIfAborted();
    const faces = new DataView(await blob.slice(start, start + chunkSize).arrayBuffer());
    for (let offset = 48; offset < faces.byteLength; offset += 50) {
      if (faces.getUint16(offset, true) !== 0) throw unsupported();
    }
  }
}

export async function inspectSource(blob: Blob, limit: number, signal?: AbortSignal) {
  if (blob.size < 84 || blob.size > limit) throw invalidSource();
  const header = await blob.slice(0, 84).arrayBuffer();
  const count = new DataView(header).getUint32(80, true);
  if (count > 0 && count <= maxTriangles && 84 + 50 * count === blob.size)
    return requirePlainFaces(blob, header, signal);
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
  await inspectSource(blob, localLimit, signal);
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

const maxHeader = 1024 * 1024 + 8192;

export async function readProjectArchive(
  blob: Blob,
  file: FileRead,
  replay: SliceStatus | null,
  signal: AbortSignal,
) {
  if (blob.size < 5 || blob.size > plateLimit + maxHeader + 4) throw invalidSource();
  const length = new DataView(await blob.slice(0, 4).arrayBuffer()).getUint32(0, true);
  let offset = length + 4;
  if (length > maxHeader || offset > blob.size) throw invalidSource();
  try {
    const { manifest, project }: ProjectDescription = JSON.parse(
      await blob.slice(4, offset).text(),
    );
    if (
      manifest.source_sha256 !== file.sha256 ||
      manifest.format !== file.file_type ||
      project.format !== file.file_type ||
      !/^[0-9a-f]{64}$/.test(project.manifest_sha256) ||
      project.acknowledged !== false ||
      !Array.isArray(manifest.plates) ||
      !manifest.plates.length ||
      manifest.plates.length > maxPlates ||
      !Array.isArray(manifest.parts) ||
      !manifest.parts.length ||
      manifest.parts.length > maxObjects ||
      manifest.parts.length !== project.parts.length
    )
      throw invalidSource();
    if (
      replay &&
      (replay.plan.project?.manifest_sha256 !== project.manifest_sha256 ||
        replay.plan.project.parts.length !== project.parts.length ||
        replay.plan.project.parts.some((sha, i) => sha !== project.parts[i]))
    )
      throw new ApiError(409, "slicing_stale", "");
    const parts: Blob[] = [];
    let triangles = 0;
    for (const [i, part] of manifest.parts.entries()) {
      signal.throwIfAborted();
      triangles += part.triangles;
      if (
        !Number.isInteger(part.triangles) ||
        part.triangles < 1 ||
        triangles > maxTriangles ||
        part.size_bytes !== 84 + 50 * part.triangles ||
        part.size_bytes > localLimit ||
        part.sha256 !== project.parts[i]
      )
        throw invalidSource();
      const mesh = blob.slice(offset, offset + part.size_bytes, "model/stl");
      if (mesh.size !== part.size_bytes || (await sha256Blob(mesh)) !== part.sha256)
        throw invalidSource();
      offset += part.size_bytes;
      parts.push(mesh);
    }
    if (offset !== blob.size) throw invalidSource();
    return { project, manifest, parts };
  } catch (error) {
    signal.throwIfAborted();
    if (error instanceof ApiError) throw error;
    throw invalidSource();
  }
}

export interface LoadedProject extends ProjectDescription {
  pieces: LoadedPlate[];
}

export async function loadProject(
  file: FileRead,
  replay: SliceStatus | null,
  signal: AbortSignal,
): Promise<LoadedProject> {
  if (file.size_bytes > localLimit) throw invalidSource();
  if (replay && (!sameSource(file, replay) || !replay.plan.project || replay.plan.extras.length))
    throw new ApiError(409, "slicing_stale", "");
  const bundle = await readSliceProject(file, signal);
  const { manifest, project, parts } = await readProjectArchive(bundle, file, replay, signal);
  const sources: MeshSource[] = [];
  for (const [index, blob] of parts.entries()) {
    const part = manifest.parts[index];
    const mesh = await parseSource(part.name, blob, null, signal);
    if (mesh.positions.length !== part.triangles * 9) throw invalidSource();
    sources.push({ ...mesh, partIndex: index });
  }
  const config = replay?.plan.configuration;
  const layouts = config
    ? [{ number: config.plate_number, objects: config.objects }, ...config.other_plates]
    : manifest.plates;
  if (
    !layouts.length ||
    layouts.length > maxPlates ||
    new Set(layouts.map((row) => row.number)).size !== layouts.length ||
    layouts.some((row) => !row.objects.length || row.objects.length > maxObjects)
  )
    throw invalidSource();
  return {
    manifest,
    project: replay?.plan.project ?? project,
    pieces: restoreLayouts(layouts, sources),
  };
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
      if (
        !sources[source] ||
        !validPose(pose) ||
        !validOptions(pose, sources[source].positions.length / 9)
      )
        throw invalidSource();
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
