import type { CollectionRead, LibraryScopeChoice, LibraryViewMode, ModelSort } from "@/types";

export type { LibraryViewMode } from "@/types";

const SORTS: readonly ModelSort[] = [
  "relevance",
  "date-desc",
  "date-asc",
  "name-asc",
  "name-desc",
  "success-desc",
  "printed-desc",
  "duration-asc",
  "filament-asc",
  "cost-asc",
];

const LIBRARY_VIEWS: readonly LibraryViewMode[] = ["all", "grouped", "multipart"];

/** Retired and unrecognized views show Everything. */
export function libraryViewMode(requested: string | null): LibraryViewMode {
  return LIBRARY_VIEWS.find((view) => view === requested) ?? "all";
}

export function collectionIdentity(params: URLSearchParams): number | null {
  const raw = params.get("cid");
  if (!params.get("c") || raw === null || !/^[1-9]\d*$/.test(raw)) return null;
  const id = Number(raw);
  return Number.isSafeInteger(id) ? id : null;
}

/** Whether a folder lists its own items or its whole subtree. Null lets the folder decide. */
export function libraryScope(params: URLSearchParams): LibraryScopeChoice | null {
  const scope = params.get("scope");
  return scope === "here" || scope === "all" ? scope : null;
}

interface LibraryPreferences {
  view: string | null;
  sort: string | null;
}

export interface LibraryLocation {
  view: LibraryViewMode;
  sort: ModelSort;
  href: string;
  section: "models" | "docs";
}

/**
 * The URL wins over initial display preferences. Retired/unrecognized modes
 * explicitly become Everything; malformed sorts become Newest. Canonicalizing
 * both values captures a reproducible navigation entry before preferences change.
 */
export function readLibraryLocation(
  source: URLSearchParams,
  preferences: LibraryPreferences = { view: null, sort: null },
  preferredSection: "models" | "docs" = "models",
): LibraryLocation {
  const params = new URLSearchParams(source);
  const requestedView =
    source.get("type") ?? (source.get("v") === "multipart" ? "multipart" : preferences.view);
  const view = libraryViewMode(requestedView);
  const requestedSort = source.get("sort") ?? preferences.sort;
  const sort = SORTS.find((candidate) => candidate === requestedSort) ?? "date-desc";
  const requestedSection = source.get("v");
  const section =
    requestedSection === "docs"
      ? "docs"
      : requestedSection !== null || source.has("type")
        ? "models"
        : preferredSection;
  if (section === "docs") params.set("v", "docs");
  else if (requestedSection !== "models") params.delete("v");
  params.set("type", view);
  params.set("sort", sort);
  return { view, sort, section, href: `/?${params}` };
}

/**
 * URL parameters that open a dialog over the Library without changing what it
 * shows. They can arrive in a deep link but never form part of
 * the displayed destination, so opening or closing one cannot replay the
 * Library's navigation entrance or rewrite card return links.
 */
export const LIBRARY_DIALOG_PARAMS = ["upload", "newCollection"] as const;

export function libraryDestinationHref(href: string): string {
  const url = new URL(href, "http://library.invalid");
  for (const key of LIBRARY_DIALOG_PARAMS) url.searchParams.delete(key);
  return `${url.pathname}?${url.searchParams}`;
}

/** Consume the one-shot request on the same URL that accepted the filters.
 * Upload stays addressable until dismissed. Only a verified lookup can rename
 * a collection, but an existing identity can take its final position immediately.
 */
export function resolveLibraryNavigation(
  filters: URLSearchParams,
  collectionId: number | null,
  resolved: Pick<CollectionRead, "id" | "path"> | undefined,
) {
  const params = new URLSearchParams(filters);
  const createCollectionRequested = params.get("newCollection") === "1";
  if (createCollectionRequested) params.delete("newCollection");
  if (params.get("c")) {
    if (resolved) params.set("c", resolved.path);
    const id = resolved?.id ?? collectionId;
    if (id !== null) {
      params.delete("cid");
      params.set("cid", String(id));
    }
  }
  const href = `/?${params}`;
  return { href, destinationHref: libraryDestinationHref(href), createCollectionRequested };
}

interface LibraryAddress {
  location: URLSearchParams;
  href: string;
  destinationHref: string;
  uploadRejected: boolean;
}

/** The href that must replace the current history entry, or null once it is settled. */
export function libraryReplacement({
  location,
  href,
  destinationHref,
  uploadRejected,
}: LibraryAddress): string | null {
  const target = uploadRejected ? destinationHref : href;
  const current = location.size ? `/?${location}` : "/";
  return current === target ? null : target;
}
