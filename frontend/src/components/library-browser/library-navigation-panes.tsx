import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { Star } from "lucide-react";
import { LibraryCollectionsPane } from "@/components/collections-pane";
import { FilterSidebar } from "@/components/filter-sidebar";
import { MobileFilterDrawer } from "@/components/mobile-filter-drawer";
import { StructuredFilters } from "@/components/structured-filters";
import { Button } from "@/components/ui/button";
import { useHasCollectionsPane } from "@/lib/collections-pane-context";
import { uiText } from "@/lib/locale";
import { useMobileFilterDrawer } from "@/lib/mobile-filter-context";
import { useNavigationShell } from "@/lib/navigation-shell";
import { historyFilters } from "@/lib/search-filters";
import { cn } from "@/lib/utils";
import type { OutlinerModelRead } from "@/types";
import { LibraryReadyFilter } from "./library-ready-filter";
import { LibrarySavedViewsMenu } from "./library-saved-views";
import type { LibrarySavedViews } from "./use-library-saved-views";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryCatalogs, LibraryFacets } from "./use-library-filter-options";
import type { LibraryNavigation } from "./use-library-navigation";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryTreeCommands } from "./use-library-tree-commands";

interface TreeActions {
  openModel: (model: OutlinerModelRead, opener: HTMLElement) => void;
  createCollection: () => void;
}

function treeProps(
  address: LibraryAddress,
  { tags, printers }: LibraryCatalogs,
  { openCollection, changeView, changeReady }: LibraryNavigation,
  { openModel, createCollection }: TreeActions,
) {
  return {
    outlinerFilters: address.baseFilters,
    tags,
    printers,
    selectedCollection: address.collection,
    selectedCollectionId: address.collectionId,
    selectedTags: address.filters.tag,
    selectedPrinterId: address.filters.printer_id,
    selectedPrinterPresence: address.filters.printer_presence,
    onCollectionChange: openCollection,
    onModelOpen: openModel,
    onTagsChange: address.setTags,
    onPrinterChange: address.setPrinter,
    onPrinterPresenceChange: address.setPrinterPresence,
    onCreateCollection: createCollection,
    canViewPrinters: address.canViewPrinters,
    libraryView: address.view,
    onLibraryViewChange: changeView,
    readyFilter: <LibraryReadyFilter value={address.ready} onChange={changeReady} />,
  };
}

/**
 * Folders and every filter in one drawer, for phones. It reads and writes the
 * same address as the tree pane.
 */
export function LibraryFilterDrawer({
  address,
  catalogs,
  facets,
  navigation,
  actions,
}: {
  address: LibraryAddress;
  catalogs: LibraryCatalogs;
  facets: LibraryFacets;
  navigation: LibraryNavigation;
  actions: TreeActions;
}) {
  const { open, closeDrawer } = useMobileFilterDrawer();
  const { searchParams } = address;
  return (
    <MobileFilterDrawer
      {...treeProps(address, catalogs, navigation, actions)}
      open={open}
      onClose={closeDrawer}
      structuredFilters={
        <StructuredFilters
          facets={facets.data}
          loading={facets.isLoading}
          error={facets.isError}
          active={address.structured}
          onChange={address.setStructured}
          uploadedAfter={searchParams.get("uploaded_after") ?? undefined}
          uploadedBefore={searchParams.get("uploaded_before") ?? undefined}
          history={historyFilters(searchParams)}
          onDateChange={address.setParam}
          onClearAll={() => navigation.clearFilters()}
        />
      }
    />
  );
}

/** The folder tree beside the grid, with the reader's favorites and saved views above it. */
export function LibraryTreePane({
  address,
  catalogs,
  navigation,
  actions,
  commands,
  reader,
  savedViews,
}: {
  address: LibraryAddress;
  catalogs: LibraryCatalogs;
  navigation: LibraryNavigation;
  actions: TreeActions;
  commands: LibraryTreeCommands;
  reader: LibraryReader;
  savedViews: LibrarySavedViews;
}) {
  const collectionsOnly = useHasCollectionsPane();
  const { savedViewsHost } = useNavigationShell();
  const { favorites } = address;
  let quickAccess: ReactNode = null;
  if (reader.isAuthenticated)
    quickAccess = (
      <>
        <Button
          variant="ghost"
          size="xs"
          aria-pressed={favorites}
          onClick={address.toggleFavorites}
          className={cn(
            " w-full justify-start px-3 text-sm",
            favorites && "bg-accent text-accent-foreground",
          )}
        >
          <Star className={cn("h-4 w-4", favorites && "fill-current")} aria-hidden />
          {uiText("Favorites")}
        </Button>
        {!savedViewsHost && <LibrarySavedViewsMenu savedViews={savedViews} rail={false} />}
      </>
    );
  return (
    <>
      <LibraryCollectionsPane>
        <FilterSidebar
          {...treeProps(address, catalogs, navigation, actions)}
          collectionsOnly={collectionsOnly}
          filtersOpen={false}
          onCollectionIntent={navigation.prefetchFolder}
          onMoveModel={commands.moveModel}
          onMoveMultipart={commands.moveMultipart}
          onMoveCollection={commands.moveCollection}
          onDeleteCollection={commands.deleteCollection}
          canManageLibrary={reader.isAdmin}
          quickAccess={quickAccess}
        />
      </LibraryCollectionsPane>
      {savedViewsHost &&
        reader.isAuthenticated &&
        createPortal(<LibrarySavedViewsMenu savedViews={savedViews} rail />, savedViewsHost)}
    </>
  );
}
