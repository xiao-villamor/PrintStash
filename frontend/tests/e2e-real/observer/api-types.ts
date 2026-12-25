/** What the public API answers, as far as the observer reads it. */
export type ApiCollection = {
  id: number;
  name: string;
  path: string;
  parent_id: number | null;
  tags: string[];
  has_readme: boolean;
  has_custom_cover: boolean;
};
export type ApiModel = {
  id: number;
  name: string;
  description: string | null;
  tags: string[];
  collection_id: number | null;
  starred: boolean;
  has_custom_cover: boolean;
  source_url: string | null;
  files: {
    id: number;
    original_filename: string;
    file_type: string;
    tags: string[];
    revision_label: string | null;
    revision_status: string | null;
    revision_notes: string | null;
    is_recommended: boolean;
  }[];
  trashed_source_files: { original_filename: string }[];
};
export type ApiDocument = {
  id: number;
  name: string;
  kind: string;
  collection_id: number | null;
  model_id: number | null;
  filename: string | null;
};
export type ApiSet = {
  id: number;
  name: string;
  description: string | null;
  collection_id: number | null;
  tags: string[];
  starred: boolean;
  effective_role: string | null;
  cover_image_uploaded: boolean;
  parts: { name: string; quantity: number; models: { id: number; name: string | null }[] }[];
};
export type ApiPermission = { username: string; role: string; include_descendants: boolean };
