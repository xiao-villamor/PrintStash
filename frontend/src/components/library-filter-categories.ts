import {
  structuredLibraryFilterLabel,
  type StructuredLibraryFilterKey,
} from "@/features/library/filters";
import { uiText } from "@/lib/locale";
import { historyKeys } from "@/lib/search-filters";
import type { ModelFacetsRead, SavedViewFilters } from "@/types";

export type LibraryFilterField =
  | StructuredLibraryFilterKey
  | "tag"
  | "printer_id"
  | "printer_presence"
  | "favorites"
  | "uploaded_after"
  | "uploaded_before"
  | (typeof historyKeys)[number];
export type ChangeLibraryFilter = (key: LibraryFilterField, values: string[]) => void;
export type LibraryFilterCategory =
  | keyof ModelFacetsRead
  | "has_similar_candidates"
  | "tags"
  | "printer"
  | "favorites"
  | "uploaded"
  | "history";

export function categoryLabel(id: LibraryFilterCategory): string {
  switch (id) {
    case "tags":
      return uiText("Tags");
    case "printer":
      return uiText("Printer");
    case "favorites":
      return uiText("Favorites");
    case "uploaded":
      return uiText("Uploaded");
    case "history":
      return uiText("Print history");
    default:
      return structuredLibraryFilterLabel(id);
  }
}

/** How many conditions of a category narrow the Library. */
export function categoryCount(id: LibraryFilterCategory, filters: SavedViewFilters): number {
  switch (id) {
    case "tags":
      return filters.tag.length;
    case "printer":
      return Number(filters.printer_id != null || filters.printer_presence != null);
    case "favorites":
      return Number(filters.favorites);
    case "uploaded":
      return Number(!!filters.uploaded_after) + Number(!!filters.uploaded_before);
    case "history":
      return historyKeys.filter((key) => filters[key] != null).length;
    case "printed":
    case "has_similar_candidates":
      return Number(filters[id] != null);
    default:
      return filters[id]?.length ?? 0;
  }
}

export function clearCategory(
  id: LibraryFilterCategory,
  filters: SavedViewFilters,
  onChange: ChangeLibraryFilter,
) {
  if (id === "tags") onChange("tag", []);
  else if (id === "printer") {
    onChange("printer_id", []);
    onChange("printer_presence", []);
  } else if (id === "uploaded") {
    onChange("uploaded_after", []);
    onChange("uploaded_before", []);
  } else if (id === "history") {
    for (const key of historyKeys) if (filters[key] != null) onChange(key, []);
  } else onChange(id, []);
}
