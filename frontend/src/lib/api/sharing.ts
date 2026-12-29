import { getJson, getPublicJson, requestApi, requestPublicApi, sendJson } from "@/lib/api/request";
import type {
  CollectionShareCreate,
  CollectionShareCreated,
  CollectionShareRead,
  PrintRequestCreate,
  PrintRequestPage,
  PrintRequestRead,
  PrintRequestReceipt,
  PrintRequestStatus,
  PublicPrintRequestRead,
  SharedCollectionRead,
  SharedFileRead,
  SharedModelPage,
  SharedModelRead,
} from "@/types/sharing";

type Reading = { signal?: AbortSignal };

function sharedPath(token: string): string {
  return `/api/v1/shared-collections/${encodeURIComponent(token)}`;
}

function sharedModelPath(token: string, model: string): string {
  return `${sharedPath(token)}/models/${encodeURIComponent(model)}`;
}

function sharedFilePath(token: string, file: string): string {
  return `${sharedPath(token)}/files/${encodeURIComponent(file)}`;
}

export function getSharedCollection(
  token: string,
  options?: Reading,
): Promise<SharedCollectionRead> {
  return getPublicJson<SharedCollectionRead>(sharedPath(token), options);
}

export function listSharedModels(
  token: string,
  page: { search: string; cursor: string | undefined },
  options?: Reading,
): Promise<SharedModelPage> {
  const params = new URLSearchParams({ limit: "48" });
  if (page.search) params.set("q", page.search);
  if (page.cursor) params.set("cursor", page.cursor);
  return getPublicJson<SharedModelPage>(`${sharedPath(token)}/models?${params}`, options);
}

export function getSharedCollectionModel(
  token: string,
  model: string,
  options?: Reading,
): Promise<SharedModelRead> {
  return getPublicJson<SharedModelRead>(sharedModelPath(token, model), options);
}

export function sharedModelThumbnailUrl(token: string, model: string): string {
  return `${sharedModelPath(token, model)}/thumbnail`;
}

export function sharedCollectionStlUrl(token: string, file: string): string {
  return `${sharedFilePath(token, file)}/stl`;
}

export function sharedCollectionMeshUrl(token: string, file: SharedFileRead): string | null {
  if (file.viewer_mesh_version === null) return null;
  const version = encodeURIComponent(file.viewer_mesh_version);
  return `${sharedFilePath(token, file.ref)}/viewer-mesh?v=${version}`;
}

export function sharedCollectionDownloadUrl(token: string, file: string): string {
  return `${sharedFilePath(token, file)}/download`;
}

export function sendPrintRequest(
  token: string,
  model: string,
  request: PrintRequestCreate,
): Promise<PrintRequestReceipt> {
  return requestPublicApi<PrintRequestReceipt>(`${sharedModelPath(token, model)}/requests`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
}

export function getPublicPrintRequest(
  token: string,
  options?: Reading,
): Promise<PublicPrintRequestRead> {
  return getPublicJson<PublicPrintRequestRead>(
    `/api/v1/print-request-status/${encodeURIComponent(token)}`,
    options,
  );
}

export function listCollectionShares(
  collectionId: number,
  options?: Reading,
): Promise<CollectionShareRead[]> {
  return getJson<CollectionShareRead[]>(`/api/v1/collections/${collectionId}/shares`, options);
}

export function createCollectionShare(
  collectionId: number,
  payload: CollectionShareCreate,
): Promise<CollectionShareCreated> {
  return sendJson<CollectionShareCreated>(
    `/api/v1/collections/${collectionId}/shares`,
    "POST",
    payload,
  );
}

export function revokeCollectionShare(
  collectionId: number,
  shareId: number,
): Promise<CollectionShareRead> {
  return requestApi<CollectionShareRead>(`/api/v1/collections/${collectionId}/shares/${shareId}`, {
    method: "DELETE",
  });
}

export function listPrintRequests(
  page: { status: PrintRequestStatus | null; beforeId: number | undefined },
  options?: Reading,
): Promise<PrintRequestPage> {
  const params = new URLSearchParams();
  if (page.status) params.set("status", page.status);
  if (page.beforeId !== undefined) params.set("before_id", String(page.beforeId));
  const query = params.size ? `?${params}` : "";
  return getJson<PrintRequestPage>(`/api/v1/print-requests${query}`, options);
}

export function getPrintRequest(id: number, options?: Reading): Promise<PrintRequestRead> {
  return getJson<PrintRequestRead>(`/api/v1/print-requests/${id}`, options);
}

export function acceptPrintRequest(id: number): Promise<PrintRequestRead> {
  return requestApi<PrintRequestRead>(`/api/v1/print-requests/${id}/accept`, { method: "POST" });
}

export function declinePrintRequest(id: number, message: string | null): Promise<PrintRequestRead> {
  return sendJson<PrintRequestRead>(`/api/v1/print-requests/${id}/decline`, "POST", { message });
}

export function markPrintRequestReady(id: number): Promise<PrintRequestRead> {
  return requestApi<PrintRequestRead>(`/api/v1/print-requests/${id}/ready`, { method: "POST" });
}

export function linkPrintRequestJobs(id: number, jobIds: number[]): Promise<PrintRequestRead> {
  return sendJson<PrintRequestRead>(`/api/v1/print-requests/${id}/jobs`, "POST", {
    job_ids: jobIds,
  });
}
