import { getJson, getPublicJson, requestApi, sendJson } from "@/lib/api/request";
import { PublicModelRead, ShareLinkCreate, ShareLinkCreated, ShareLinkRead } from "@/types";

// Public (unauthenticated) — used by the /share/:token page.
export function getSharedModel(
  token: string,
  options?: { signal?: AbortSignal },
): Promise<PublicModelRead> {
  return getPublicJson<PublicModelRead>(`/api/v1/share/${encodeURIComponent(token)}`, options);
}

export function sharedStlUrl(token: string, fileId: number): string {
  return `/api/v1/share/${encodeURIComponent(token)}/files/${fileId}/stl`;
}

export function sharedThumbnailUrl(token: string): string {
  return `/api/v1/share/${encodeURIComponent(token)}/thumbnail`;
}

export function sharedDownloadUrl(token: string, fileId: number): string {
  return `/api/v1/share/${encodeURIComponent(token)}/files/${fileId}/download`;
}

export function sharedGcodeUrl(token: string, fileId: number): string {
  return `/api/v1/share/${encodeURIComponent(token)}/files/${fileId}/toolpath`;
}

// Authenticated management.
export function createModelShare(
  modelId: number,
  payload: ShareLinkCreate,
): Promise<ShareLinkCreated> {
  return sendJson<ShareLinkCreated>(`/api/v1/models/${modelId}/shares`, "POST", payload);
}

export function listModelShares(
  modelId: number,
  options?: { signal?: AbortSignal; limit?: number; beforeId?: number },
): Promise<ShareLinkRead[]> {
  const params = new URLSearchParams();
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.beforeId !== undefined) params.set("before_id", String(options.beforeId));
  const path = `/api/v1/models/${modelId}/shares`;
  return getJson<ShareLinkRead[]>(params.size ? `${path}?${params}` : path, options);
}

export function revokeShare(shareId: number): Promise<ShareLinkRead> {
  return requestApi<ShareLinkRead>(`/api/v1/shares/${shareId}`, { method: "DELETE" });
}
