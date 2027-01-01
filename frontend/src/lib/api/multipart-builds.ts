import { getJson, requestApi, jsonHeaders, type GetJsonOptions } from "./request";
import type { MultipartBuild } from "@/types/multipart-builds";
import type { BatchCreate, RoutingStrategy } from "@/types";

const base = "/api/v1/multipart-builds";
export interface MultipartBuildPage {
  includeArchived: boolean;
  multipartModelId: number | null;
  offset: number;
}
export function listMultipartBuilds(
  { includeArchived, multipartModelId, offset }: MultipartBuildPage,
  options: GetJsonOptions = {},
): Promise<MultipartBuild[]> {
  const set = multipartModelId === null ? "" : `&multipart_model_id=${multipartModelId}`;
  return getJson(`${base}?include_archived=${includeArchived}&offset=${offset}&limit=50${set}`, {
    ...options,
  });
}
export function getMultipartBuild(
  id: number,
  options: GetJsonOptions = {},
): Promise<MultipartBuild> {
  return getJson(`${base}/${id}`, { ...options });
}
export function createMultipartBuild(body: {
  name: string;
  multipart_model_id: number;
  object_quantity: number;
}): Promise<MultipartBuild> {
  return requestApi(base, { method: "POST", headers: jsonHeaders(), body: JSON.stringify(body) });
}
export function selectBuildRevision(
  id: number,
  partId: number,
  body: { version: number; choice_id?: number; revision_id: number | null },
): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/parts/${partId}`, {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  });
}
export function saveBuildPartPlan(
  id: number,
  partId: number,
  body: {
    version: number;
    units_per_job: number;
    job_count: number;
    strategy: RoutingStrategy;
    printer_id?: number;
    target_group?: string;
  },
): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/parts/${partId}/plan`, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  });
}
export function queueBuildPart(
  id: number,
  partId: number,
  body: {
    version: number;
    units_per_job: number;
    job_count: number;
    expected_remaining_units: number;
    confirm_excess: boolean;
    routing: Omit<BatchCreate, "file_id" | "quantity" | "start">;
  },
): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/parts/${partId}/queue`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  });
}
export function confirmBuildResult(
  id: number,
  attemptId: number,
  body: { version: number; valid_units: number; idempotency_key: string },
): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/attempts/${attemptId}/confirm`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  });
}
export function duplicateMultipartBuild(id: number, name: string): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/duplicate`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify({ name }),
  });
}
export function archiveMultipartBuild(
  id: number,
  version: number,
  archived: boolean,
): Promise<MultipartBuild> {
  return requestApi(`${base}/${id}/archive`, {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify({ version, archived }),
  });
}
