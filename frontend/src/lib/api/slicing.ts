import { getAuthenticatedBlob, getJson, jsonHeaders, requestApi, sendForm } from "./request";
import type {
  SliceCatalog,
  SliceComparison,
  SliceHistoryPage,
  SliceInput,
  SliceRequest,
  SliceStatus,
  SliceSummary,
  SliceValidation,
  SlicingEngine,
  StagedSource,
} from "@/types/slicing";

const root = "/api/v1/slicing";
const statusPath = (id: string) => `${root}/requests/${encodeURIComponent(id)}`;

export function slicingEngines(signal: AbortSignal) {
  return getJson<{ enabled: boolean; engines: SlicingEngine[] }>(`${root}/engines`, { signal });
}

export function slicingProfiles(engineId: string, signal: AbortSignal) {
  const params = new URLSearchParams({ engine_id: engineId });
  return getJson<SliceCatalog>(`${root}/profiles?${params}`, { signal });
}

export function sliceHistory(modelId: number, before: string | null, signal: AbortSignal) {
  const params = new URLSearchParams({ model_id: String(modelId), limit: "50" });
  if (before !== null) params.set("before", before);
  return getJson<SliceHistoryPage>(`${root}/requests?${params}`, { signal });
}

export function getSlice(id: string, signal: AbortSignal) {
  return getJson<SliceStatus>(statusPath(id), { signal });
}

export function compareSlices(left: string, right: string, signal: AbortSignal) {
  return getJson<SliceComparison>(`${root}/compare?${new URLSearchParams({ left, right })}`, {
    signal,
  });
}

export function stageSliceSource(modelId: number, file: File, signal: AbortSignal) {
  const data = new FormData();
  data.set("file", file);
  data.set("model_id", String(modelId));
  return sendForm<StagedSource>(`${root}/sources`, data, signal);
}

export function readSliceSource(id: string, index: number, signal: AbortSignal) {
  return getAuthenticatedBlob(`${statusPath(id)}/sources/${index}`, signal);
}

export function readSliceModel(fileId: number, signal: AbortSignal) {
  return getAuthenticatedBlob(`/api/v1/files/${fileId}/download`, signal);
}

export function validateSlice(input: SliceInput, signal: AbortSignal) {
  return requestApi<SliceValidation>(`${root}/validate`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(input),
    signal,
  });
}

export function startSlice(request: SliceRequest, signal: AbortSignal) {
  return requestApi<SliceStatus>(`${root}/requests`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(request),
    signal,
  });
}

export function cancelSlice(id: string, signal: AbortSignal) {
  return requestApi<SliceStatus>(`${statusPath(id)}/cancel`, { method: "POST", signal });
}

export function saveSlice(id: string, revisionLabel: string | null, signal: AbortSignal) {
  return requestApi<SliceStatus>(`${statusPath(id)}/save`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify({ revision_label: revisionLabel }),
    signal,
  });
}

export function sliceGcodePath(slice: SliceSummary) {
  return `${statusPath(slice.id)}/gcode`;
}
