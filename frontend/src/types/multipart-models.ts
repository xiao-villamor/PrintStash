import type { TrashPurgeRead } from "./models";
import type { CollectionRole } from "./models";
import type { DocumentListItem } from "./documents";

export interface MultipartModelReference {
  id: number;
  /** The composition row id. Candidates do not have one until selected. */
  choice_id?: number;
  name: string | null;
  slug: string | null;
  thumbnail_url: string | null;
  source_file_count: number;
  gcode_revision_count: number;
  known_good_revision_count: number;
  available: boolean;
  /** Set only for choices imported from the pre-0.13 part-options tables. */
  legacy_label?: string | null;
  /** The exact legacy file selected by an imported choice, when available. */
  source_file_id?: number | null;
}

export interface MultipartModelListItem {
  edit_epoch: string;
  edit_version: number;
  id: number;
  name: string;
  slug: string;
  description: string | null;
  collection: string | null;
  collection_id: number | null;
  /** Names of the collection's visible ancestors, e.g. `Parts/Brackets`; null outside one. */
  collection_label: string | null;
  part_count: number;
  available_part_count: number;
  model_count: number;
  guide_count: number;
  cover_model_id: number | null;
  /** User-selected image URL, independent from every linked Model. */
  cover_image_url: string | null;
  /** A private cover uploaded to PrintStash is available for this set. */
  cover_image_uploaded: boolean;
  cover_thumbnail_url: string | null;
  /** Readable Models referenced by this set; used for organised library grouping. */
  member_model_ids: number[];
  /** Tags attached to the set itself, independent from member Model tags. */
  tags: string[];
  /** Per-user favorite state for this set. */
  starred: boolean;
  effective_role: CollectionRole | null;
  updated_at: string;
}

export interface MultipartPartRead {
  quantity: number;
  id: number;
  name: string;
  sort_order: number;
  models: MultipartModelReference[];
}

export interface MultipartModelRead extends MultipartModelListItem {
  created_at: string;
  parts: MultipartPartRead[];
  guides: DocumentListItem[];
}

export interface MultipartModelCreate {
  parts?: MultipartPartsWrite["parts"];
  name: string;
  description?: string | null;
  collection_id?: number | null;
}

export interface MultipartModelUpdate {
  name?: string;
  description?: string | null;
  /** Present moves the set (null is the Vault); absent leaves it in place. */
  collection_id?: number | null;
}

export interface MultipartPartsWrite {
  name: string;
  description: string | null;
  collection_id: number | null;
  cover_model_id: number | null;
  cover_image_url: string | null;
  parts: Array<{
    name: string;
    quantity: number;
    choices: Array<{ model_id: number; choice_id?: number }>;
  }>;
}

export type MultipartModelCandidate = MultipartModelReference;

export interface TrashedMultipartModelRead {
  id: number;
  name: string;
  slug: string;
  collection: string | null;
  part_count: number;
  deleted_at: string;
  expires_at: string | null;
}

export interface MultipartTrashPurgeRead extends TrashPurgeRead {
  purged_multipart_model_ids: number[];
}
