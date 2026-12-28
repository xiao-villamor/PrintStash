import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import {
  CollectionsPaneContext,
  CollectionsPaneOpenContext,
  CollectionsPanePresenceContext,
  useCollectionsPane,
  type CollectionsPaneState,
} from "@/lib/collections-pane-context";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useAuth } from "@/lib/auth-context";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { useLastVaultHref } from "@/lib/last-collection";
import { readLibraryLocation } from "@/features/library/url";
import { narrowsLibrary, readLibraryFilters } from "@/features/library/filters";
import {
  collectionIdentity,
  rememberedLibraryView,
  rememberLibraryView,
  treeModelFolderHref,
} from "@/features/library/collection-navigation";
import { FilterSidebar } from "@/components/filter-sidebar";
import { useMediaQuery } from "@/lib/use-media-query";
import { LibrarySearch } from "@/components/library-search";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { useContentReveal } from "@/lib/use-content-reveal";
import { useCollectionsPaneMotion } from "./use-collections-pane-motion";
import { PendingSidebar, SavedViewsSidebar } from "@/components/context-panels";

declare module "react" {
  interface CSSProperties {
    "--workbench-sidebar-width"?: string;
  }
}

function storedWidth() {
  try {
    const raw = localStorage.getItem("ps-sidebar-width");
    const width = raw === null ? 320 : Number(raw);
    return Number.isFinite(width) ? Math.max(0, Math.min(520, width)) : 320;
  } catch {
    return 320;
  }
}

function watchViewport(notify: () => void) {
  window.addEventListener("resize", notify);
  return () => window.removeEventListener("resize", notify);
}

function maximumPaneWidth() {
  // Give the tree at most a third of a tablet. On larger screens it can grow
  // further as long as a tablet's width remains for the rail and the page.
  const width = window.innerWidth;
  return Math.min(520, Math.max(256, Math.floor(width / 3), width - 768));
}

function storedPreference(key: string): boolean | null {
  try {
    const value = localStorage.getItem(key);
    return value === "open" ? true : value === "closed" ? false : null;
  } catch {
    return null;
  }
}

/** Shell geometry is independent of Library entity selection and mutation scopes. */
export function CollectionsPaneProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  if (!user) throw new Error("Collections pane requires a private session");
  const storageKey = `printstash.collections-pane.${user.id}`;
  const [preferredWidth, updateWidth] = useState(storedWidth);
  const maximumWidth = useSyncExternalStore(watchViewport, maximumPaneWidth);
  const width = Math.min(preferredWidth, maximumWidth);
  const setWidth = useCallback(
    (value: number) => updateWidth(Math.max(0, Math.min(maximumWidth, value))),
    [maximumWidth],
  );
  useEffect(() => {
    try {
      localStorage.setItem("ps-sidebar-width", String(preferredWidth));
    } catch {
      /* Session preference remains usable. */
    }
  }, [preferredWidth]);
  const [preference, setPreference] = useState(() => storedPreference(storageKey));
  const [host, attach] = useState<HTMLDivElement | null>(null);
  const [breadcrumbHost, attachBreadcrumbs] = useState<HTMLDivElement | null>(null);
  const home = pathname === "/home";
  const settings = pathname === "/settings" && searchParams.get("section") !== "trash";
  const routeScope = `${pathname}:${settings}`;
  const [requestedMode, setRequestedMode] = useState<{
    scope: string;
    mode: "collections" | "search" | "pending" | "views";
  } | null>(null);
  // A temporary tool selection belongs to this visit, not a future return.
  if (requestedMode && requestedMode.scope !== routeScope) {
    setRequestedMode(
      requestedMode.mode === "search" && pathname === "/"
        ? { scope: routeScope, mode: "search" }
        : null,
    );
  }
  const mode =
    requestedMode?.scope === routeScope
      ? requestedMode.mode
      : pathname === "/search"
        ? "search"
        : "collections";
  const requestedHere = requestedMode?.scope === routeScope;
  const open = home ? requestedHere : (!settings || requestedHere) && (preference ?? true);
  useEffect(() => {
    if (preference === null) return;
    try {
      localStorage.setItem(storageKey, preference ? "open" : "closed");
    } catch {
      /* The pane remains usable without persistent preferences. */
    }
  }, [storageKey, preference]);
  const value = useMemo<CollectionsPaneState>(
    () => ({
      host,
      attach,
      breadcrumbHost,
      attachBreadcrumbs,
      open,
      width,
      maximumWidth,
      setWidth,
      toggle: () => {
        if (home) {
          setRequestedMode(open ? null : { scope: routeScope, mode: "collections" });
          return;
        }
        if (!open && settings && requestedMode?.scope !== routeScope)
          setRequestedMode({ scope: routeScope, mode: "collections" });
        setPreference(!open);
      },
      mode,
      showCollections: () => {
        if (!home) setPreference(true);
        setRequestedMode({ scope: routeScope, mode: "collections" });
      },
      showSearch: () => {
        if (home) {
          router.push("/search");
          return;
        }
        setPreference(true);
        setRequestedMode({ scope: routeScope, mode: "search" });
        // Opening the tool keeps the displayed Library: the current collection
        // stays the search scope until the user widens it in the panel.
        if (pathname === "/" && searchParams.get("v") !== "docs") return;
        const next = new URLSearchParams(pathname === "/" ? searchParams : "");
        next.set("v", "models");
        router.push(`/?${next}`);
      },
      showPending: () => {
        if (!home) setPreference(true);
        setRequestedMode({ scope: routeScope, mode: "pending" });
      },
      dismissTool: () => setRequestedMode(null),
      showSavedViews: () => {
        if (!home) setPreference(true);
        setRequestedMode({ scope: routeScope, mode: "views" });
      },
    }),
    [
      host,
      breadcrumbHost,
      home,
      open,
      mode,
      routeScope,
      width,
      maximumWidth,
      setWidth,
      pathname,
      searchParams,
      router,
      requestedMode,
      settings,
    ],
  );
  return (
    <CollectionsPaneContext.Provider value={value}>
      <CollectionsPaneOpenContext.Provider value={open}>
        <CollectionsPanePresenceContext.Provider value={true}>
          <div className="contents" style={{ "--workbench-sidebar-width": `${width}px` }}>
            {children}
          </div>
        </CollectionsPanePresenceContext.Provider>
      </CollectionsPaneOpenContext.Provider>
    </CollectionsPaneContext.Provider>
  );
}

// A closed pane needs no data on first load. Once revealed, keep the same
// tree through the closing animation and subsequent toggles so its filter,
// expansion and scroll state survive.
function useRevealed(visible: boolean) {
  const [revealed, setRevealed] = useState(visible);
  if (visible && !revealed) setRevealed(true);
  return visible || revealed;
}

/** Feature owners retain their navigation data while the shell owns the frame. */
export function WorkbenchSidebarContent({ children }: { children: ReactNode }) {
  const pane = useCollectionsPane();
  const revealed = useRevealed(!pane || (pane.open && pane.mode === "collections"));
  const desktop = useMediaQuery("(min-width: 768px)");
  const { settle } = useLibraryStartup();
  useEffect(() => {
    // The drawer owns readiness on phones. A desktop with no visible tree
    // must still release secondary reads once cards and media are ready.
    if (desktop && !revealed) settle("tree", "ready");
  }, [desktop, revealed, settle]);
  if (!revealed) return null;
  if (!pane) return children;
  return pane.host ? createPortal(children, pane.host) : null;
}

export { WorkbenchSidebarContent as LibraryCollectionsPane };

/** Collection breadcrumb data and commands remain in the mounted Library owner. */
export function LibraryBreadcrumbs({ children }: { children: ReactNode }) {
  const pane = useCollectionsPane();
  if (!pane) return children;
  return pane.breadcrumbHost ? createPortal(children, pane.breadcrumbHost) : null;
}

function NavigationCollections({ fromRoot, open }: { fromRoot: boolean; open: boolean }) {
  const revealed = useRevealed(open);
  return revealed ? <NavigationTree fromRoot={fromRoot} /> : null;
}

function NavigationTree({ fromRoot }: { fromRoot: boolean }) {
  const { user } = useAuth();
  const router = useRouter();
  const lastVaultHref = useLastVaultHref();
  const source = new URL(fromRoot ? "/" : lastVaultHref, window.location.origin);
  const [preferredView, setPreferredView] = useState(rememberedLibraryView);
  const location = readLibraryLocation(source.searchParams, { view: preferredView, sort: null });
  const parsed = readLibraryFilters(source.searchParams, location, user?.is_superuser === true);
  const { filters, baseFilters, params } = parsed;
  function navigate(change: (params: URLSearchParams) => void) {
    const next = new URLSearchParams(params);
    change(next);
    router.push(`/?${next}`);
  }
  return (
    <FilterSidebar
      collectionsOnly
      navigationOnly
      filtersOpen={false}
      readinessEnabled={false}
      outlinerFilters={baseFilters}
      tags={[]}
      printers={[]}
      selectedCollection={filters.collection}
      selectedCollectionId={collectionIdentity(params)}
      selectedTags={filters.tag}
      selectedPrinterId={filters.printer_id}
      selectedPrinterPresence={filters.printer_presence}
      onCollectionChange={(path, id = null) =>
        navigate((next) => {
          next.delete("cid");
          if (path && id !== null) next.set("cid", String(id));
          if (path) next.set("c", path);
          else next.delete("c");
        })
      }
      onModelOpen={(model) =>
        router.push(
          treeModelFolderHref(model, { ...location, narrowed: narrowsLibrary(baseFilters) }),
          { state: { treeModelId: model.id } },
        )
      }
      onTagsChange={(tags) =>
        navigate((next) => {
          next.delete("tag");
          for (const tag of tags) next.append("tag", tag);
        })
      }
      onPrinterChange={(id) =>
        navigate((next) => {
          next.delete("printer_presence");
          if (id === null) next.delete("printer_id");
          else next.set("printer_id", String(id));
        })
      }
      onPrinterPresenceChange={(presence) =>
        navigate((next) => {
          next.delete("printer_id");
          if (presence === null) next.delete("printer_presence");
          else next.set("printer_presence", presence);
        })
      }
      onCreateCollection={() => navigate((next) => next.set("newCollection", "1"))}
      canViewPrinters={user?.is_superuser === true}
      canManageLibrary={user?.is_superuser === true}
      libraryView={location.view}
      onLibraryViewChange={(view) => {
        rememberLibraryView(view);
        setPreferredView(view);
      }}
    />
  );
}

/** A full-height sibling of the content column; TopBar starts after this pane. */
export function CollectionsPaneHost() {
  const pane = useCollectionsPane();
  const pathname = usePathname();
  if (!pane) throw new Error("Collections pane host requires its shell provider");
  const { attach, open, mode } = pane;
  const { viewport, content } = useCollectionsPaneMotion(open, pathname);
  const sectionMotion = useContentReveal(`${mode}:${pathname === "/" ? "library" : "navigation"}`, {
    enabled: open,
    timing: "press",
  });
  return (
    <div
      ref={viewport}
      id="collections-pane"
      data-collections-pane
      data-open={open}
      inert={!open}
      aria-hidden={!open}
      className="collections-pane-shell hidden h-full min-h-0 shrink-0 md:flex"
    >
      <div ref={content} className="collections-pane-content flex h-full min-h-0 shrink-0">
        <div ref={sectionMotion} className="workbench-section-content flex h-full w-full min-h-0">
          <div
            ref={attach}
            className={`flex h-full w-full min-h-0 ${mode !== "collections" ? "hidden" : ""}`}
          >
            {pathname !== "/" && mode === "collections" && (pathname !== "/home" || open) ? (
              <NavigationCollections fromRoot={pathname === "/home"} open={open} />
            ) : null}
          </div>
          {mode === "search" ? <SearchSidebar /> : null}
          {mode === "pending" ? <PendingSidebar /> : null}
          {mode === "views" ? <SavedViewsSidebar /> : null}
        </div>
      </div>
    </div>
  );
}

/** On phones the same search control sits above the global results. */
export function MobileLibrarySearch() {
  const pane = useCollectionsPane();
  const pathname = usePathname();
  const desktop = useMediaQuery("(min-width: 768px)");
  if (desktop || pathname !== "/" || !pane?.open || pane.mode !== "search") return null;
  return (
    <div className="shrink-0 border-b border-border bg-card px-3 py-2">
      <LibrarySearch placement="mobile" />
    </div>
  );
}

function SearchSidebar() {
  useUiLocale();
  const { user } = useAuth();
  const key = `printstash.recent-searches.${user?.id}`;
  const [recent, setRecent] = useState<string[]>(() => {
    try {
      const stored: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
      if (!Array.isArray(stored)) return [];
      return stored
        .filter((item): item is string => {
          // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Parsed local storage is the untyped boundary; only string queries belong in this user's recent list.
          return typeof item === "string";
        })
        .slice(0, 8);
    } catch {
      return [];
    }
  });
  function rememberSearch(query: string) {
    const trimmed = query.trim();
    if (!trimmed || trimmed.length > 512) return;
    setRecent((previous) => [trimmed, ...previous.filter((item) => item !== trimmed)].slice(0, 8));
  }
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(recent));
    } catch {
      /* Recent queries remain usable in this tab when storage is unavailable. */
    }
  }, [key, recent]);
  return (
    <aside aria-label={uiText("Search panel")} className="flex h-full w-full shrink-0 flex-col">
      <h2 className="flex h-12 shrink-0 items-center px-4 font-mono text-2xs font-medium uppercase tracking-[.06em] text-muted-foreground">
        {uiText("Search")}
      </h2>
      <LibrarySearch
        placement="sidebar"
        recent={recent}
        onSearchCommit={rememberSearch}
        onRecentRemove={(query) =>
          setRecent((previous) => previous.filter((item) => item !== query))
        }
        onRecentClear={() => setRecent([])}
      />
    </aside>
  );
}
