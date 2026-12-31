import type { EditingBase } from "@/types/editing";
import { editHeaders, requireEditingReceipt } from "./editing";
import { getJson, sendAction, sendForm, sendJson, type GetJsonOptions } from "@/lib/api/request";
import type { DocumentListItem, DocumentRead, DocumentVisibility, SharedDocument } from "@/types";

export const MODEL_DOCUMENT_PAGE_SIZE = 100;

export function listModelDocuments(
  modelId: number,
  offset: number,
  options?: GetJsonOptions,
): Promise<DocumentListItem[]> {
  const query = new URLSearchParams({
    model_id: String(modelId),
    limit: String(MODEL_DOCUMENT_PAGE_SIZE + 1),
    offset: String(offset),
  });
  return getJson<DocumentListItem[]>(`/api/v1/documents?${query}`, options);
}

export function listSharedDocuments(modelId: number, offset: number, signal: AbortSignal) {
  const query = new URLSearchParams({
    model_id: String(modelId),
    limit: String(MODEL_DOCUMENT_PAGE_SIZE + 1),
    offset: String(offset),
  });
  return getJson<SharedDocument[]>(`/api/v1/documents/shared?${query}`, { signal });
}

export interface DocumentListQuery {
  collection: string | null;
  direct: boolean;
  q: string | null;
}

export function listDocuments(
  { collection, direct, q }: DocumentListQuery,
  options?: GetJsonOptions,
): Promise<DocumentListItem[]> {
  const query = new URLSearchParams();
  if (collection) query.set("collection", collection);
  if (direct) query.set("direct", "true");
  if (q) query.set("q", q);
  return getJson<DocumentListItem[]>(`/api/v1/documents${query.size ? `?${query}` : ""}`, options);
}

export function getDocument(id: number, signal?: AbortSignal): Promise<DocumentRead> {
  return getJson<DocumentRead>(`/api/v1/documents/${id}`, { signal });
}

export interface DocumentCreate {
  name: string;
  collection_id: number | null;
  body?: string;
  multipart_model_id?: number | null;
  model_id?: number;
  model_visibility?: DocumentVisibility;
}

/** Repeating a request with the same `key` returns the document it already created. */
export function createDocument(payload: DocumentCreate, key: string): Promise<DocumentRead> {
  return sendJson<DocumentRead>("/api/v1/documents", "POST", payload, { "Idempotency-Key": key });
}

export function uploadDocument(
  file: File,
  collectionId: number | null,
  name?: string,
  target?:
    | { multipartModelId: number }
    | { modelId: number }
    | { modelVisibility: DocumentVisibility },
): Promise<DocumentRead> {
  const form = new FormData();
  form.append("file", file);
  if (collectionId != null) form.append("collection_id", String(collectionId));
  if (target && "modelVisibility" in target)
    form.append("model_visibility", target.modelVisibility);
  if (name) form.append("name", name);
  if (target && "multipartModelId" in target)
    form.append("multipart_model_id", String(target.multipartModelId));
  if (target && "modelId" in target) form.append("model_id", String(target.modelId));
  return sendForm<DocumentRead>("/api/v1/documents/upload", form);
}

export function updateDocument(
  id: number,
  payload: { name?: string; body?: string; model_visibility?: DocumentVisibility },
  base: EditingBase,
): Promise<DocumentRead> {
  return sendJson<DocumentRead>(
    `/api/v1/documents/${id}`,
    "PUT",
    payload,
    editHeaders("document", id, base),
  ).then((saved) => {
    if (saved.id !== id) throw new Error("Invalid Document acknowledgement");
    requireEditingReceipt(saved, base);
    return saved;
  });
}

export function deleteDocument(id: number): Promise<void> {
  return sendAction(`/api/v1/documents/${id}`, "DELETE");
}

export function uploadDocumentImage(id: number, file: File): Promise<{ url: string }> {
  const form = new FormData();
  form.append("file", file);
  return sendForm<{ url: string }>(`/api/v1/documents/${id}/images`, form);
}
