import { useCallback, useEffect, useMemo, useState } from "react";
import {
  rememberedLibraryView,
  rememberLibraryView,
} from "@/features/library/collection-navigation";
import type { LibraryFilterField } from "@/components/library-filter-categories";
import { narrowsLibrary, readLibraryFilters, savedViewHref } from "@/features/library/filters";
import { writeReadyFilter } from "@/features/library/ready-filter";
import {
  collectionIdentity,
  readLibraryLocation,
  type LibraryViewMode,
} from "@/features/library/url";
import { readVaultView, rememberVaultView } from "@/lib/last-collection";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { historyKeys } from "@/lib/search-filters";
import type { LibraryScopeChoice, ModelSort, SavedViewRead } from "@/types";
import type { ReadyFilter } from "@/types/ready-filter";
import type { LibraryReader } from "./use-library-reader";

const LIBRARY_SORT_KEY = "ps-vault-sort";

export function readVaultPreference(key: string): string | null {
  if (!("window" in globalThis)) return null;
  return localStorage.getItem(key);
}

export type LibraryAddress = ReturnType<typeof useLibraryAddress>;

/**
 * The URL owns what the Library shows: folder, filters, order, mode and tab.
 *
 * Every filter and display choice replaces the current history entry; only
 * opening a folder or widening its scope adds one. A `narrowed` address lists matches from the whole
 * subtree instead of browsing one folder. The Library shell restores the
 * remembered tab together with its verified collection.
 */
export function useLibraryAddress({ isAdmin, verifiedId }: LibraryReader) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const filterQuery = searchParams.toString();
  const [initialPreferences] = useState(() => ({
    view: rememberedLibraryView(),
    sort: readVaultPreference(LIBRARY_SORT_KEY),
  }));
  const [initialSection] = useState(() => readVaultView(verifiedId));
  const location = useMemo(() => {
    const params = new URLSearchParams(filterQuery);
    if (params.get("favorites") === "true") params.set("v", "models");
    return readLibraryLocation(params, initialPreferences, initialSection);
  }, [filterQuery, initialPreferences, initialSection]);
  const { params, filters, structured, baseFilters } = useMemo(
    () => readLibraryFilters(new URLSearchParams(location.href.split("?")[1]), location, isAdmin),
    [location, isAdmin],
  );
  useEffect(() => {
    if (initialPreferences.view === "organized" || initialPreferences.view === "components")
      rememberLibraryView("all");
  }, [initialPreferences.view]);
  useEffect(() => {
    if (verifiedId !== null) rememberVaultView(verifiedId, location.section);
  }, [location.section, verifiedId]);

  function rewrite(edit: (params: URLSearchParams) => void) {
    const next = new URLSearchParams(searchParams.toString());
    edit(next);
    router.replace(next.size ? `/?${next}` : "/");
  }
  const applyFilters = useCallback(
    (saved: SavedViewRead["filters"]) => {
      const href = savedViewHref(saved, isAdmin);
      if (saved.section === "search") router.push(href);
      else router.replace(href);
    },
    [isAdmin, router],
  );

  const query = searchParams.get("q") ?? "";
  const ready = filters.ready ?? null;
  return {
    searchParams,
    params,
    filters,
    structured,
    baseFilters,
    query,
    canViewPrinters: isAdmin,
    searchQuery: filters.q ?? undefined,
    collection: filters.collection,
    collectionId: collectionIdentity(searchParams),
    favorites: filters.favorites,
    view: location.view,
    sort: location.sort,
    section: location.section,
    scope: filters.scope,
    ready,
    narrowed: ready !== null || narrowsLibrary(baseFilters),
    hasActiveFilters:
      ready !== null ||
      filters.favorites ||
      filters.tag.length > 0 ||
      filters.printer_id !== null ||
      filters.printer_presence !== null ||
      !!query.trim() ||
      Object.values(structured).some((values) => values.length > 0) ||
      searchParams.has("uploaded_after") ||
      searchParams.has("uploaded_before") ||
      historyKeys.some((key) => searchParams.has(key)),
    rewrite,
    applyFilters,
    folderHref(path: string | null, id: number | null) {
      const next = new URLSearchParams(searchParams.toString());
      next.delete("cid");
      if (id !== null) next.set("cid", String(id));
      if (path) next.set("c", path);
      else next.delete("c");
      return next.size ? `/?${next}` : "/";
    },
    setParam(key: string, value: string | null) {
      rewrite((next) => {
        if (value) next.set(key, value);
        else next.delete(key);
      });
    },
    setScope(scope: LibraryScopeChoice) {
      const next = new URLSearchParams(searchParams.toString());
      next.set("scope", scope);
      router.push(`/?${next}`);
    },
    setTags(tags: string[]) {
      rewrite((next) => {
        next.delete("tag");
        tags.forEach((tag) => next.append("tag", tag));
      });
    },
    setPrinter(id: number | null) {
      rewrite((next) => {
        next.delete("printer_presence");
        if (id !== null) next.set("printer_id", String(id));
        else next.delete("printer_id");
      });
    },
    setPrinterPresence(presence: "any" | "none" | null) {
      rewrite((next) => {
        next.delete("printer_id");
        if (presence !== null) next.set("printer_presence", presence);
        else next.delete("printer_presence");
      });
    },
    setStructured(key: LibraryFilterField, values: string[]) {
      rewrite((next) => {
        next.delete(key);
        if (key === "printer_id") next.delete("printer_presence");
        if (key === "printer_presence") next.delete("printer_id");
        values.forEach((value) => next.append(key, value));
      });
    },
    setView(view: LibraryViewMode) {
      rewrite((next) => {
        next.set("v", "models");
        next.set("type", view);
      });
    },
    setReady(next: ReadyFilter | null) {
      rewrite((params) => {
        writeReadyFilter(params, next);
        if (next) params.set("v", "models");
      });
    },
    toggleFavorites() {
      rewrite((next) => {
        if (filters.favorites) next.delete("favorites");
        else next.set("favorites", "true");
      });
    },
    selectSort(sort: ModelSort) {
      rewrite((next) => next.set("sort", sort));
      localStorage.setItem(LIBRARY_SORT_KEY, sort);
    },
  };
}
