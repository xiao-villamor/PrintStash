import type { JsonValue } from "@/types/json";
import { getJson, requestApi, sendJson } from "./request";

/** The widgets Home can draw; mirrors `HomeWidget` on the server. */
export const HOME_WIDGETS = [
  "recent_models",
  "continue",
  "attention",
  "library_figures",
  "collections",
  "heaviest_models",
  "inbox",
  "printers",
  "storage",
  "print_month",
  "utilization",
  "most_printed",
  "printer_activity",
  "spools",
  "clock",
  "system_load",
  "ready_to_print",
] as const;

export type HomeWidget = (typeof HOME_WIDGETS)[number];

/** One widget's cell on the twelve-column grid: top-left corner, then its span. */
export interface Placement {
  widget: HomeWidget;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface HomeLayout {
  widgets: Placement[];
  /** False while the account still sees the default arrangement. */
  customized: boolean;
}

export function getHomeLayout(options: { signal?: AbortSignal } = {}): Promise<HomeLayout> {
  return getJson<HomeLayout>("/api/v1/home/layout", options);
}

export function saveHomeLayout(widgets: Placement[]): Promise<HomeLayout> {
  return sendJson<HomeLayout>("/api/v1/home/layout", "PUT", { widgets });
}

export function resetHomeLayout(): Promise<HomeLayout> {
  return requestApi<HomeLayout>("/api/v1/home/layout", { method: "DELETE" });
}

/** What a layout file or link would place for this account. Nothing is stored. */
export interface HomeLayoutPreview {
  widgets: Placement[];
  unavailable: HomeWidget[];
}

export function exportHomeLayout(): Promise<JsonValue> {
  return getJson<JsonValue>("/api/v1/home/layout/export");
}

/** `file` is whatever a person picked or a link held: the server decides whether it is a layout Home can draw. */
export function previewHomeLayout(file: JsonValue): Promise<HomeLayoutPreview> {
  return sendJson<HomeLayoutPreview>("/api/v1/home/layout/preview", "POST", file);
}

export interface HeaviestModel {
  model_id: number;
  name: string;
  size_bytes: number;
  file_count: number;
}

export interface LibraryGrowth {
  model_count: number;
  multipart_model_count: number;
  file_count: number;
  collection_count: number;
  collections_with_content: number;
  weeks: { starts_on: string; added: number }[];
}

export interface CollectionSize {
  collection_id: number;
  name: string;
  path: string;
  model_count: number;
  multipart_model_count: number;
}

export function getHeaviestModels(limit: number, options: { signal?: AbortSignal } = {}) {
  return getJson<HeaviestModel[]>(`/api/v1/models/stats/heaviest?limit=${limit}`, options);
}

export function getLibraryGrowth(weeks: number, options: { signal?: AbortSignal } = {}) {
  return getJson<LibraryGrowth>(`/api/v1/models/stats/growth?weeks=${weeks}`, options);
}

export function getLargestCollections(limit: number, options: { signal?: AbortSignal } = {}) {
  return getJson<CollectionSize[]>(`/api/v1/models/stats/collections?limit=${limit}`, options);
}
