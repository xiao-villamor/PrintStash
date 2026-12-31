import type { CollectionRole } from "./models";

export type DocumentKind = "markdown" | "pdf" | "other";

export interface DocumentListItem {
  id: number;
  name: string;
  kind: DocumentKind;
  collection: string | null;
  collection_id: number | null;
  multipart_model_id: number | null;
  model_id: number | null;
  filename: string | null;
  effective_role: CollectionRole | null;
  updated_at: string;
  edit_epoch: string;
  edit_version: number;
}

export type DocumentVisibility = "collection" | "direct" | "subtree";

export interface SharedDocument {
  id: number;
  name: string;
  collection_id: number;
  collection_name: string;
}

export interface DocumentRead extends DocumentListItem {
  model_visibility: DocumentVisibility | null;
  body: string | null;
}
