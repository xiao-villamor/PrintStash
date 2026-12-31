import {
  findKnownFiles,
  type KnownFile,
  type KnownFileConfirmation,
} from "@/lib/api/artifact-uploads";
import { sha256Blob } from "@/lib/artifact-upload";

export type ConfirmedFiles = ReadonlyMap<File, KnownFileConfirmation>;
export type KnownFiles = ReadonlyMap<File, KnownFile>;

const DIGESTS_PER_REQUEST = 200;
const digests = new WeakMap<Blob, Promise<string>>();

/** The digest of a file, computed once however often it is asked. */
export function fileDigest(blob: Blob): Promise<string> {
  const known = digests.get(blob);
  if (known) return known;
  const digest = sha256Blob(blob);
  digests.set(blob, digest);
  digest.catch(() => digests.delete(blob));
  return digest;
}

/** The Models the reader may edit that already hold these files' bytes. */
export async function knownFiles(
  files: readonly File[],
  signal: AbortSignal,
): Promise<Map<File, KnownFile>> {
  const named: [File, string][] = [];
  for (const file of files) {
    signal.throwIfAborted();
    named.push([file, await fileDigest(file)]);
  }
  const matches = new Map<string, KnownFile>();
  for (let start = 0; start < named.length; start += DIGESTS_PER_REQUEST) {
    signal.throwIfAborted();
    const sent = named.slice(start, start + DIGESTS_PER_REQUEST).map(([, digest]) => digest);
    for (const match of (await findKnownFiles(sent, signal)).matches)
      matches.set(match.sha256, match);
  }
  return new Map(
    named.flatMap(([file, digest]) => {
      const match = matches.get(digest);
      return match ? [[file, match]] : [];
    }),
  );
}

export const inTrash = ({ state }: KnownFile) =>
  state === "file_trashed" || state === "model_trashed";

export function confirmed(matches: KnownFiles): ConfirmedFiles {
  return new Map(
    [...matches].map(([file, match]) => [
      file,
      { existing_model_id: match.model_id, restore_existing: inTrash(match) },
    ]),
  );
}

/**
 * A G-code sent with its source belongs to that source's Model, so only the Model
 * the source already has can hold a copy that matters.
 */
export function pairedMatches(matches: Map<File, KnownFile>, mesh: File, gcode: File): KnownFiles {
  const source = matches.get(mesh);
  if (matches.get(gcode)?.model_id !== source?.model_id) matches.delete(gcode);
  return matches;
}
