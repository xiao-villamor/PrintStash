import { downloadAuthenticatedFile, getJson, type GetJsonOptions } from "@/lib/api/request";
import type { SourceArchive, SourceArchivePage } from "@/types";

/** Archives read per page; the server caps a page at 500. */
export const SOURCE_ARCHIVE_PAGE_SIZE = 100;

/** One folder's archive files by name; `null` is the library root. */
export function listSourceArchives(
  collectionId: number | null,
  offset: number,
  options?: GetJsonOptions,
): Promise<SourceArchivePage> {
  const query = new URLSearchParams({
    limit: String(SOURCE_ARCHIVE_PAGE_SIZE),
    offset: String(offset),
  });
  if (collectionId !== null) query.set("collection_id", String(collectionId));
  return getJson<SourceArchivePage>(`/api/v1/source-archives?${query}`, options);
}

/** Save an archive file from its Library source under its own name. */
export function downloadSourceArchive(archive: SourceArchive): Promise<void> {
  return downloadAuthenticatedFile(`/api/v1/source-archives/${archive.id}/download`, archive.name);
}
