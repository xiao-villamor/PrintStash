import type { ModelPreviews } from "./previews";
import type {
  LibraryViewMode,
  ListModelsParams,
  ModelBoundingBoxRead,
  ModelListItem,
  ModelSort,
} from "./models";
import type { MultipartModelListItem } from "./multipart-models";

export type LibraryBrowseEntry =
  | { kind: "model"; model: ModelListItem }
  | { kind: "multipart"; multipart: MultipartModelListItem };

export interface LibraryAuthority {
  browse_revision: string;
  authorization_revision: string;
  /** Advanced by derived mesh measurements, which browse_revision ignores. */
  geometry_revision: string;
}

export interface LibraryBrowsePage extends Omit<LibraryAuthority, "geometry_revision"> {
  /** Set only when the view filters by measured extent: its membership depends on it. */
  geometry_revision: string | null;
  /** Absent on servers predating automatic folder scope. */
  effective_direct?: boolean;
  items: LibraryBrowseEntry[];
  next_cursor: string | null;
  /** Combined card count, not the number of Models. */
  total: number;
}

export interface LibraryBrowseParams extends Omit<ListModelsParams, "offset" | "limit"> {
  auto_scope?: boolean;
  view: LibraryViewMode;
  sort: ModelSort;
  limit: number;
}

export interface LibraryThumbnailProjection {
  items: {
    model_id: number;
    thumbnail_url: string | null;
    previews: ModelPreviews;
    bounding_box: ModelBoundingBoxRead | null;
  }[];
  authorization_revision: string;
}

export interface LibraryPreviewItem {
  kind: "model" | "multipart";
  id: number;
  thumbnail_url: string | null;
}

export interface LibraryCollectionPreview {
  items: LibraryPreviewItem[];
  authorization_revision: string;
  image_url?: string | null;
}
