import type { EditingBase } from "@/types/editing";
import { editHeaders, requireEditingReceipt } from "@/lib/api/editing";
import {
  getJson,
  sendAction,
  sendForm,
  sendJson,
  requestApi,
  jsonHeaders,
  type GetJsonOptions,
} from "@/lib/api/request";
import {
  CollectionCover,
  CollectionCreate,
  CollectionLookupRead,
  CollectionPage,
  CollectionRole,
  CollectionPermissionRead,
  CollectionPermissionUpdate,
  CollectionRead,
  CollectionReadmeRead,
  CollectionTrashPurgeRead,
  TagCreate,
  TagRead,
  TrashedCollectionRead,
} from "@/types";

/** One page of a collection's children, or of the caller's top level when `parentId` is null. */
export function listCollectionChildren(
  parentId: number | null,
  cursor: string | null = null,
  limit = 200,
  options: GetJsonOptions = {},
): Promise<CollectionPage> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (parentId !== null) params.set("parent_id", String(parentId));
  if (cursor !== null) params.set("cursor", cursor);
  return getJson<CollectionPage>(`/api/v1/collections/children?${params}`, {
    ...options,
  });
}

/** The collection at `path` with its visible ancestors, root first. */
export function lookupCollection(
  path: string,
  options: GetJsonOptions = {},
): Promise<CollectionLookupRead> {
  const params = new URLSearchParams({ path });
  return getJson<CollectionLookupRead>(`/api/v1/collections/lookup?${params}`, {
    ...options,
  });
}

/** Resolve a previously saved collection id without walking the tree. */
export function lookupCollectionById(
  id: number,
  options: GetJsonOptions = {},
): Promise<CollectionLookupRead> {
  return getJson<CollectionLookupRead>(`/api/v1/collections/lookup?id=${id}`, {
    ...options,
  });
}

/** Collections whose name contains `query`, held at `minRole` or above. */
export function searchCollections(
  query: string,
  minRole: CollectionRole = "view",
  cursor: string | null = null,
  limit = 20,
  options: GetJsonOptions = {},
): Promise<CollectionPage> {
  const params = new URLSearchParams({ q: query, min_role: minRole, limit: String(limit) });
  if (cursor !== null) params.set("cursor", cursor);
  return getJson<CollectionPage>(`/api/v1/collections/search?${params}`, {
    ...options,
  });
}

export function createCollection(payload: CollectionCreate): Promise<CollectionRead> {
  return sendJson<CollectionRead>("/api/v1/collections", "POST", payload);
}

export function deleteCollection(id: number, recursive = false): Promise<void> {
  const url = `/api/v1/collections/${id}${recursive ? "?recursive=true" : ""}`;
  return sendAction(url, "DELETE");
}

/** Trashed collections the caller administers, each the top of its trashed tree. */
export function listCollectionTrash(
  options: GetJsonOptions = {},
): Promise<TrashedCollectionRead[]> {
  return getJson<TrashedCollectionRead[]>("/api/v1/collections/trash", options);
}

/** Restores a trashed collection and the descendants trashed with it. */
export function restoreCollection(
  id: number,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<void> {
  return requestApi<void>(`/api/v1/collections/${id}/restore`, {
    method: "POST",
    signal: options.signal,
  });
}

/** Permanently deletes a trashed collection and its trashed descendants. */
export function purgeCollection(
  id: number,
  confirmStorageRisk: boolean,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<CollectionTrashPurgeRead> {
  const query = confirmStorageRisk ? "?confirm_storage_risk=true" : "";
  return requestApi<CollectionTrashPurgeRead>(`/api/v1/collections/${id}/purge${query}`, {
    method: "DELETE",
    signal: options.signal,
  });
}

async function saveCollection<T extends EditingBase>(
  id: number,
  part: { method: "PATCH" | "PUT"; path: "" | "/tags" | "/readme" },
  payload: { name: string } | { tags: string[] } | { readme: string | null },
  base: EditingBase,
): Promise<T> {
  const saved = await sendJson<T>(
    `/api/v1/collections/${id}${part.path}`,
    part.method,
    payload,
    editHeaders("collection", id, base),
  );
  requireEditingReceipt(saved, base);
  return saved;
}

/** A move carries no draft that a newer version could overwrite, so it sends no base. */
export function moveCollection(id: number, parentId: number | null): Promise<CollectionRead> {
  return sendJson<CollectionRead>(`/api/v1/collections/${id}`, "PATCH", { parent_id: parentId });
}

export function renameCollection(
  id: number,
  name: string,
  base: EditingBase,
): Promise<CollectionRead> {
  return saveCollection(id, { method: "PATCH", path: "" }, { name }, base);
}

export function getCollectionCover(id: number, options?: GetJsonOptions): Promise<CollectionCover> {
  return getJson<CollectionCover>(`/api/v1/collections/${id}/cover`, options);
}

export function setCollectionCover(id: number, cover: CollectionCover): Promise<CollectionCover> {
  return sendJson<CollectionCover>(`/api/v1/collections/${id}/cover`, "PUT", cover);
}

export function regenerateCollectionThumbnails(id: number): Promise<{ queued: number }> {
  return requestApi<{ queued: number }>(`/api/v1/collections/${id}/thumbnails/regenerate`, {
    method: "POST",
  });
}

export function replaceCollectionTags(
  id: number,
  tags: string[],
  base: EditingBase,
): Promise<CollectionRead> {
  return saveCollection(id, { method: "PUT", path: "/tags" }, { tags }, base);
}

export function getCollectionReadme(
  id: number,
  options: GetJsonOptions = {},
): Promise<CollectionReadmeRead> {
  return getJson<CollectionReadmeRead>(`/api/v1/collections/${id}/readme`, {
    ...options,
  });
}

export function setCollectionReadme(
  id: number,
  readme: string | null,
  base: EditingBase,
): Promise<CollectionReadmeRead> {
  return saveCollection(id, { method: "PUT", path: "/readme" }, { readme }, base);
}

export function uploadCollectionImage(id: number, file: File): Promise<{ url: string }> {
  const form = new FormData();
  form.append("file", file);
  return sendForm<{ url: string }>(`/api/v1/collections/${id}/images`, form);
}

export function listCollectionPermissions(
  id: number,
  options: GetJsonOptions = {},
): Promise<CollectionPermissionRead[]> {
  return getJson<CollectionPermissionRead[]>(`/api/v1/collections/${id}/permissions`, {
    ...options,
  });
}

export function updateCollectionPermission(
  collectionId: number,
  userId: number,
  payload: CollectionPermissionUpdate,
): Promise<CollectionPermissionRead> {
  return requestApi<CollectionPermissionRead>(
    `/api/v1/collections/${collectionId}/permissions/${userId}`,
    {
      method: "PUT",
      headers: jsonHeaders(),
      body: JSON.stringify(payload),
    },
  );
}

export function grantAllCollectionPermissions(userId: number, role: CollectionRole): Promise<void> {
  return requestApi<void>(`/api/v1/collections/permissions/all/${userId}`, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify({ role }),
  });
}

export function deleteCollectionPermission(collectionId: number, userId: number): Promise<void> {
  return requestApi<void>(`/api/v1/collections/${collectionId}/permissions/${userId}`, {
    method: "DELETE",
  });
}

export function listTags(options?: GetJsonOptions): Promise<TagRead[]> {
  return getJson<TagRead[]>("/api/v1/tags", options);
}

export function createTag(payload: TagCreate): Promise<TagRead> {
  return sendJson<TagRead>("/api/v1/tags", "POST", payload);
}

export function deleteTag(id: number): Promise<void> {
  return sendAction(`/api/v1/tags/${id}`, "DELETE");
}
