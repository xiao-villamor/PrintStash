import { archiveCollectionName, dirOf, folderWithin, joinFolders } from "@/lib/bulk-upload";
import { repeatedPartNames } from "@/lib/multipart-model-presentation";

const NAME_LIMIT = 128;

/** A Collection an import fills, by the names of its folders; "" is the Library root. */
export interface Destination {
  path: string;
  count: number;
}

/** The chosen Collection: the server decides by its path, a person reads its label. */
export interface ImportParent {
  path: string;
  label: string;
}

const stem = (entry: string) => (entry.split("/").at(-1) ?? entry).replace(/\.[^.]+$/, "");

/**
 * The name each chosen entry suggests for its piece. Entries that share a file
 * name take as much of their folder as tells them apart.
 */
export function suggestedPartNames(entries: readonly string[]): Map<string, string> {
  const names = new Map(entries.map((entry) => [entry, stem(entry)]));
  const depth = Math.max(0, ...entries.map((entry) => entry.split("/").length));
  for (let level = 1; level <= depth; level += 1) {
    const clashing = clashes(names);
    if (clashing.length === 0) break;
    for (const entry of clashing) {
      const folders = dirOf(entry).split("/").filter(Boolean).slice(-level);
      const extension = level === depth ? (entry.split(".").at(-1) ?? "") : "";
      const apart = [folders.join(" / "), extension].filter(Boolean).join(", ");
      if (apart) names.set(entry, `${stem(entry)} (${apart})`.slice(0, NAME_LIMIT));
    }
  }
  return names;
}

function clashes(names: ReadonlyMap<string, string>): string[] {
  const entries = [...names.keys()];
  const repeated = new Set([
    ...repeatedPartNames(entries.map((entry) => names.get(entry) ?? "")),
    ...[...repeatedPartNames(entries.toReversed().map((entry) => names.get(entry) ?? ""))].map(
      (index) => entries.length - 1 - index,
    ),
  ]);
  return [...repeated].map((index) => entries[index]);
}

function collectionFolder(folder: string, archiveFolders: ReadonlySet<string>): string {
  const parts = folder.split("/");
  return parts
    .map((part, index) =>
      archiveFolders.has(parts.slice(0, index + 1).join("/")) ? archiveCollectionName(part) : part,
    )
    .join("/");
}

/** Every Collection an import fills and how many files it gets. */
export function archiveDestinations({
  parent,
  archiveName,
  models,
  documents,
  archiveFolders,
}: {
  parent: ImportParent;
  archiveName: string;
  models: Iterable<string>;
  documents: number;
  archiveFolders: ReadonlySet<string>;
}): Destination[] {
  const home = inside(parent, archiveCollectionName(archiveName));
  return grouped([
    ...Array.from({ length: documents }, () => home),
    ...[...models].map((model) =>
      inside(home, collectionFolder(dirOf(model.replaceAll("\\", "/")), archiveFolders)),
    ),
  ]);
}

/** The same for a folder uploaded file by file, from the folder of each file. */
export function folderDestinations(parent: ImportParent, folders: Iterable<string>): Destination[] {
  return grouped([...folders].map((folder) => inside(parent, folder)));
}

function inside({ path, label }: ImportParent, folder: string): ImportParent {
  const rest = folderWithin(path, folder);
  return { path: joinFolders(path, rest), label: joinFolders(label, rest) };
}

function grouped(targets: readonly ImportParent[]): Destination[] {
  const filled = new Map<string, Destination>();
  for (const { path, label } of targets) {
    const key = path.toLowerCase();
    const { path: shown, count } = filled.get(key) ?? { path: label, count: 0 };
    filled.set(key, { path: shown, count: count + 1 });
  }
  return [...filled.values()].sort((a, b) =>
    a.path.localeCompare(b.path, undefined, { numeric: true }),
  );
}
