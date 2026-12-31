import { getJson, type GetJsonOptions } from "./request";
import { modelListSearch } from "./models";
import type {
  CardRevision,
  LibraryAuthority,
  LibraryBrowsePage,
  LibraryBrowseParams,
  LibrarySelectionPage,
  LibraryThumbnailProjection,
  LibraryCollectionPreview,
} from "@/types/library-browse";

type LibraryView = Omit<LibraryBrowseParams, "limit"> & { cursor?: string };

function libraryViewSearch(params: LibraryView & { limit?: number }): URLSearchParams {
  const search = modelListSearch(params);
  search.set("view", params.view);
  search.set("sort", params.sort);
  if (params.auto_scope) search.set("auto_scope", "true");
  if (params.cursor) search.set("cursor", params.cursor);
  return search;
}

export function listLibraryPage(
  params: LibraryBrowseParams & { cursor?: string },
  options?: GetJsonOptions,
): Promise<LibraryBrowsePage> {
  return getJson<LibraryBrowsePage>(`/api/v1/models/browse?${libraryViewSearch(params)}`, options);
}

/** Every item the same parameters list, as many per answer as the server allows. */
export function listLibrarySelection(
  params: LibraryView,
  options?: GetJsonOptions,
): Promise<LibrarySelectionPage> {
  return getJson<LibrarySelectionPage>(
    `/api/v1/models/browse/selection?${libraryViewSearch(params)}`,
    options,
  );
}

export function getLibraryRevision(options?: GetJsonOptions): Promise<LibraryAuthority> {
  return getJson<LibraryAuthority>("/api/v1/models/browse/revision", options);
}

export function getCardRevisions(
  ids: readonly number[],
  options?: GetJsonOptions,
): Promise<{ items: CardRevision[] }> {
  const search = new URLSearchParams();
  for (const id of ids) search.append("model_id", String(id));
  return getJson<{ items: CardRevision[] }>(
    `/api/v1/models/browse/card-revisions?${search}`,
    options,
  );
}

export function getCollectionPreview(
  collection: string,
  options?: GetJsonOptions,
): Promise<LibraryCollectionPreview> {
  const search = new URLSearchParams({ collection });
  return getJson<LibraryCollectionPreview>(
    `/api/v1/models/browse/collection-preview?${search}`,
    options,
  );
}

export function getLibraryThumbnails(
  ids: number[],
  options?: GetJsonOptions,
): Promise<LibraryThumbnailProjection> {
  const search = new URLSearchParams();
  for (const id of ids) search.append("model_id", String(id));
  return getJson<LibraryThumbnailProjection>(`/api/v1/models/browse/thumbnails?${search}`, options);
}
