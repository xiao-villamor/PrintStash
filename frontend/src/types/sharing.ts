import type { PreviewLook } from "./config";
import type { ArtifactFileType } from "./models";
import type { PrintJobState } from "./printers";

export interface CollectionShareCreate {
  expires_in_days: number;
  include_descendants: boolean;
  allow_download: boolean;
  allow_requests: boolean;
}

export interface CollectionShareRead {
  id: number;
  collection_id: number;
  expires_at: string;
  include_descendants: boolean;
  allow_download: boolean;
  allow_requests: boolean;
  access_count: number;
  created_at: string;
  is_active: boolean;
}

export interface CollectionShareCreated extends CollectionShareRead {
  token: string;
  url: string;
}

export type SharedCover = { kind: "image"; url: string } | { kind: "models"; model_refs: string[] };

/** What a visitor sees of a shared Collection. It is named by opaque references only. */
export interface SharedCollectionRead {
  name: string;
  readme: string | null;
  cover: SharedCover | null;
  allow_download: boolean;
  allow_requests: boolean;
  request_retention_days: number;
}

export interface SharedModelSummary {
  ref: string;
  name: string;
  has_thumbnail: boolean;
}

export interface SharedModelPage {
  items: SharedModelSummary[];
  next_cursor: string | null;
}

export interface SharedFileRead {
  ref: string;
  original_filename: string;
  file_type: ArtifactFileType;
  size_bytes: number;
  bbox_x_mm: number | null;
  bbox_y_mm: number | null;
  bbox_z_mm: number | null;
  triangle_count: number | null;
  /** Changes with the compact mesh; null until one is derived. */
  viewer_mesh_version: string | null;
}

export interface SharedModelRead extends SharedModelSummary {
  description: string | null;
  files: SharedFileRead[];
  preview_look: PreviewLook;
}

export interface PrintRequestCreate {
  /** The same key for the same request, so a repeat makes no second one. */
  request_key: string;
  name: string;
  contact: string | null;
  quantity: number;
  material_wish: string | null;
  message: string | null;
}

export interface PrintRequestReceipt {
  token: string;
  url: string;
}

export type PrintRequestStatus = "received" | "accepted" | "printing" | "ready" | "declined";

export interface PublicPrintRequestRead {
  model_name: string;
  quantity: number;
  material_wish: string | null;
  status: PrintRequestStatus;
  decline_message: string | null;
  created_at: string;
  retention_days: number;
}

export interface PrintRequestRead {
  id: number;
  /** Null once the Model is gone or this account may not see it. */
  model_id: number | null;
  model_name: string;
  collection_name: string;
  requester_name: string;
  contact: string | null;
  quantity: number;
  material_wish: string | null;
  message: string | null;
  status: PrintRequestStatus;
  decline_message: string | null;
  created_at: string;
  closed_at: string | null;
  jobs: { id: number; state: PrintJobState }[];
}

export interface PrintRequestPage {
  items: PrintRequestRead[];
  next_before_id: number | null;
}

export interface PrintRequestSummary {
  /** Whether this account has requests, or a link that accepts them. */
  visible: boolean;
  open: number;
}
