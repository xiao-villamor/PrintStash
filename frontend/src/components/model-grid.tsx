"use client";

import { lazy, Suspense, useRef, useState } from "react";
import { FolderArchives } from "@/components/folder-archives";
import { LibraryCollectionsRegion } from "@/components/library-collections-region";
import { ModelGalleryDrag } from "@/components/model-gallery-drag";
import { ModelMoveReview } from "@/components/model-move-review";
import { NewCollectionCard, NewCollectionPlaceholder } from "@/components/new-collection-card";
import { Localized } from "@/components/ui/localized";
import { useSavedViews } from "@/features/library/saved-views";
import { useLibraryThumbnails } from "@/features/library/thumbnails";
import { useI18n } from "@/lib/i18n";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useThumbnailArrivals } from "@/lib/use-thumbnail-arrivals";
import { cn } from "@/lib/utils";
import type { CollectionRead, ModelListItem, PrinterRead, TagRead } from "@/types";
import { activeLibraryFilters } from "./library-browser/active-library-filters";
import { LibraryActiveFilters } from "./library-browser/library-active-filters";
import { LibraryBatchActions } from "./library-browser/library-batch-actions";
import { LibraryBreadcrumbTrail } from "./library-browser/library-breadcrumb-trail";
import { CollectionCoverDialog } from "./library-browser/library-collection-cards";
import { CollectionTitle } from "./library-browser/library-collection-title";
import { LibraryDocuments, LibraryDocumentsNav } from "./library-browser/library-documents";
import { LibraryEmpty } from "./library-browser/library-empty";
import { LibraryFind } from "./library-browser/library-find";
import { describeOnlyFolders, libraryFolderLayout } from "./library-browser/library-folder-layout";
import {
  CollectionMeta,
  LibraryHeader,
  LibraryHeaderActions,
} from "./library-browser/library-header";
import { LibraryInspectorPane } from "./library-browser/library-inspector-pane";
import { LibraryModelGrid } from "./library-browser/library-model-grid";
import { NewMultipartDialog } from "./library-browser/library-multipart-draft";
import { LibraryFilterDrawer, LibraryTreePane } from "./library-browser/library-navigation-panes";
import { NewCollectionDialog } from "./library-browser/library-new-collection";
import { LibraryNotices } from "./library-browser/library-notices";
import { LibraryPagination } from "./library-browser/library-pagination";
import { SaveLibraryViewDialog } from "./library-browser/library-saved-views";
import { LibraryReadyResults } from "./library-browser/library-ready";
import { LibraryScroller } from "./library-browser/library-scroller";
import { LibrarySelectionBar } from "./library-browser/library-selection-bar";
import { ModelGridSkeleton } from "./library-browser/library-skeletons";
import {
  Subcollections,
  SubcollectionsPlaceholder,
} from "./library-browser/library-subcollections";
import { LibraryTagDialogs } from "./library-browser/library-tag-editors";
import {
  CollectionOverviewToolbar,
  LibraryFilterButton,
  LibraryMoreActions,
  LibraryToolbar,
} from "./library-browser/library-toolbar";
import { LibraryUploadDialog } from "./library-browser/library-upload";
import {
  COLLECTION_NAME_LIMIT,
  useCollectionCreation,
} from "./library-browser/use-collection-creation";
import { useLibraryAccess } from "./library-browser/use-library-access";
import { useLibraryAddress } from "./library-browser/use-library-address";
import { useLibraryArrivals } from "./library-browser/use-library-arrivals";
import { useCollectionCards } from "./library-browser/use-library-collection-cards";
import {
  useCanonicalAddress,
  useLibraryDestination,
} from "./library-browser/use-library-destination";
import {
  useLibraryCatalogs,
  useLibraryFacets,
  useLibraryStatusCounts,
} from "./library-browser/use-library-filter-options";
import { useLibraryFolders } from "./library-browser/use-library-folders";
import { useLibraryInspection } from "./library-browser/use-library-inspection";
import { useLibraryModelCards } from "./library-browser/use-library-model-cards";
import { useLibraryNavigation } from "./library-browser/use-library-navigation";
import { useLibraryPages, useLibraryScope } from "./library-browser/use-library-pages";
import { useLibraryReader } from "./library-browser/use-library-reader";
import { useLibraryReady } from "./library-browser/use-library-ready";
import { useLibraryResult } from "./library-browser/use-library-result";
import { useLibrarySavedViews } from "./library-browser/use-library-saved-views";
import { useLibrarySelection } from "./library-browser/use-library-selection";
import { useLibrarySettling } from "./library-browser/use-library-settling";
import { useLibraryShortcuts } from "./library-browser/use-library-shortcuts";
import { useLibrarySurface } from "./library-browser/use-library-surface";
import { useLibraryTagEditors } from "./library-browser/use-library-tag-editors";
import { useLibraryTreeCommands } from "./library-browser/use-library-tree-commands";
import { useLibraryTreeReveal } from "./library-browser/use-library-tree-reveal";
import { useLibraryUpload } from "./library-browser/use-library-upload";
import { useMultipartDraft } from "./library-browser/use-multipart-draft";
import { useToolbarMenu } from "./library-browser/use-toolbar-menu";

const CollectionShareDialog = lazy(() =>
  import("@/components/collection-share-dialog").then((module) => ({
    default: module.CollectionShareDialog,
  })),
);

export interface BrowserInitialData {
  models: ModelListItem[];
  tags: TagRead[];
  printers: PrinterRead[];
}

/**
 * The Library screen. Each concern owns its state and writes in
 * `library-browser/`; this component only orders their reads and places their
 * regions. The reads start in the order listed here.
 */
export function ModelBrowser({ initial }: { initial?: BrowserInitialData }) {
  const { locale } = useI18n();
  const startup = useLibraryStartup();
  const reader = useLibraryReader();
  const catalogs = useLibraryCatalogs(reader.isAdmin, initial?.printers);
  const savedViewReads = useSavedViews(startup.canLoad("saved-views"));
  const address = useLibraryAddress(reader);
  const destination = useLibraryDestination(address, reader.verifiedId);
  const scope = useLibraryScope(address);
  const facets = useLibraryFacets(scope, catalogs.enabled);
  const pages = useLibraryPages(address, destination, scope);
  const printable = useLibraryReady(address);
  const statusCounts = useLibraryStatusCounts(address, scope, pages, {
    facets,
    enabled: catalogs.enabled,
  });
  const folders = useLibraryFolders(address, destination, pages.measure);
  const result = useLibraryResult(address, destination, pages, folders, reader.refreshAuth);
  const { snapshot, listing, authority } = result;
  const arrivals = useLibraryArrivals(result);
  const surface = useLibrarySurface(address, pages, folders, result);
  const thumbnails = useLibraryThumbnails(
    listing.models,
    result.firstPage,
    result.onAuthorityRetired,
  );
  useThumbnailArrivals(listing.models, thumbnails.refresh);
  const selection = useLibrarySelection(result.entry, address, listing, pages.params);
  useLibrarySettling(result, surface, {
    pagesStale: pages.query.refreshRequired,
    selecting: selection.active,
  });
  const readsIntent = startup.complete && result.ready && !result.busy;
  const navigation = useLibraryNavigation(address, destination, pages, selection, readsIntent);
  const access = useLibraryAccess(reader, address, destination);
  const upload = useLibraryUpload(
    address,
    destination.destinationHref,
    access,
    reader.isAuthenticated,
  );
  useCanonicalAddress(address, destination, upload.rejected);
  const inspection = useLibraryInspection(result, address.section, surface.content);
  const openTreeModel = useLibraryTreeReveal(address, pages, result, surface, inspection);
  useLibraryShortcuts(
    surface.content,
    inspection,
    selection,
    reader.isAuthenticated && !printable.active,
  );
  const treeCommands = useLibraryTreeCommands(reader, result);
  const savedViews = useLibrarySavedViews(savedViewReads, address, selection, reader.isAdmin);
  const creation = useCollectionCreation(reader, address, destination, access);
  const multipart = useMultipartDraft(destination.collection, result.href);
  const tagEditors = useLibraryTagEditors();
  const [sharing, setSharing] = useState<CollectionRead | null>(null);
  const collectionCards = useCollectionCards(
    reader,
    result,
    navigation,
    selection,
    access.canUpload ? treeCommands.moveModel : undefined,
    setSharing,
  );
  const modelCards = useLibraryModelCards(result, selection, inspection, tagEditors, {
    tags: catalogs.tags,
    showsFolder: pages.includeSubfolders,
    selectable: reader.isAuthenticated,
    draggable: access.canUpload,
    readsIntent,
  });
  const menu = useToolbarMenu();
  const modelsRegion = useRef<HTMLDivElement>(null);

  const { overview, opensSubtree } = describeOnlyFolders(address, pages, result);
  if (opensSubtree) scope.openSubtree();
  if (authority.authorizationChanged || thumbnails.authorizationChanged)
    return (
      <div aria-busy="true">
        <ModelGridSkeleton compact={surface.compact} />
      </div>
    );

  const layout = libraryFolderLayout(overview, address, destination, folders, result, {
    access,
    reader,
  });
  const browsing = address.section === "models";
  const documentsOpen = !browsing && !address.favorites;
  const activeFilters = activeLibraryFilters(address, catalogs, locale);
  const treeActions = { openModel: openTreeModel, createCollection: creation.toggle };
  const filterButton = (
    <LibraryFilterButton
      key={savedViews.applied}
      address={address}
      catalogs={catalogs}
      facets={facets}
      activeCount={activeFilters.length - Number(!!address.query.trim())}
      onReset={() => navigation.clearFilters({ keepLocation: true })}
    />
  );
  const moreActions = (
    <LibraryMoreActions
      address={address}
      menu={menu}
      canCreate={access.editsFolder}
      onNewMultipart={() => multipart.start()}
      onShare={
        result.collection && reader.canEdit(result.collection)
          ? () => setSharing(result.collection)
          : undefined
      }
    />
  );
  const nothingListed =
    listing.items.length === 0 && listing.collections.length === 0 && !result.hasMore;

  function modelsContent() {
    if (result.loading || result.modelsPending)
      return (
        <ModelGridSkeleton compact={surface.compact} onCapacityChange={folders.receiveCapacity} />
      );
    if (printable.active)
      return (
        <LibraryReadyResults
          reads={printable}
          surface={surface}
          inspection={inspection}
          cards={modelCards}
          onShowAll={() => navigation.changeReady(null)}
        />
      );
    if ((result.error && snapshot === null) || overview) return null;
    if (nothingListed)
      return (
        <LibraryEmpty
          address={address}
          access={access}
          navigation={navigation}
          filterCount={activeFilters.length}
          isAdmin={reader.isAdmin}
          onUpload={upload.startWithFiles}
        />
      );
    return (
      <LibraryModelGrid
        surface={surface}
        result={result}
        arrivals={arrivals}
        inspection={inspection}
        cards={modelCards}
      >
        <LibraryPagination
          result={result}
          pages={pages}
          folders={folders}
          restoring={surface.reading.status === "restoring"}
        />
      </LibraryModelGrid>
    );
  }

  return (
    <ModelGalleryDrag onMove={treeCommands.moveModel}>
      <Localized>
        <ModelMoveReview moves={treeCommands.modelMoves} />
        <SaveLibraryViewDialog draft={savedViews.draft} />
        <LibraryUploadDialog upload={upload} />
        <NewMultipartDialog multipart={multipart} />
        <LibraryFilterDrawer
          address={address}
          catalogs={catalogs}
          facets={facets}
          navigation={navigation}
          actions={treeActions}
        />
        <LibraryTreePane
          address={address}
          catalogs={catalogs}
          navigation={navigation}
          actions={treeActions}
          commands={treeCommands}
          reader={reader}
          savedViews={savedViews}
        />
        <LibraryFind
          models={listing.models}
          available={browsing && !printable.active}
          surface={surface}
        />
        <LibraryScroller
          surface={surface}
          inspection={inspection}
          section={address.section}
          upload={{ canUpload: access.canUpload, startWithDrop: upload.startWithDrop }}
          selectionBar={
            <LibrarySelectionBar selection={selection} listing={listing} offersItems={browsing} />
          }
        >
          <LibraryBreadcrumbTrail
            address={address}
            destination={destination}
            result={result}
            verifiedId={reader.verifiedId}
            onOpen={navigation.openCollection}
          />
          <LibraryHeader
            inFolder={result.collection !== null}
            compact={layout.compactHeader}
            identity={
              <>
                <CollectionTitle
                  reader={reader}
                  address={address}
                  destination={destination}
                  result={result}
                />
                <CollectionMeta
                  reader={reader}
                  address={address}
                  destination={destination}
                  result={result}
                  layout={layout}
                />
              </>
            }
          >
            <LibraryHeaderActions
              access={access}
              layout={layout}
              onNewCollection={creation.toggle}
              onNewMultipart={() => multipart.start()}
              onUpload={upload.start}
            />
          </LibraryHeader>
          <LibraryActiveFilters filters={activeFilters} onClear={() => navigation.clearFilters()} />
          <NewCollectionDialog
            form={creation.form}
            canType={reader.isAuthenticated}
            canSubmit={access.canCreateCollection}
          />
          {documentsOpen && (
            <LibraryDocumentsNav onModels={() => address.setParam("v", "models")} />
          )}
          {documentsOpen && (address.collection === null || destination.collection !== null) ? (
            <LibraryDocuments
              collection={destination.collection}
              path={address.collection}
              canCreate={access.editsFolder}
            />
          ) : (
            <div className="library-content-reveal flex-1 flex flex-col bg-background">
              <LibraryNotices
                result={result}
                pages={pages}
                reading={surface.reading}
                onLeave={() => navigation.openCollection(null)}
              />
              {overview && (
                <div className="collection-overview-toolbar-wrap px-4 sm:px-6">
                  <CollectionOverviewToolbar
                    menu={menu}
                    moreActions={moreActions}
                    filters={filterButton}
                    selection={reader.isAuthenticated ? selection : null}
                  />
                </div>
              )}
              <LibraryCollectionsRegion
                followingContent={modelsRegion}
                present={
                  !printable.active &&
                  (layout.reservedCollections > 0 ||
                    (!result.loading && listing.collections.length > 0))
                }
                enabled={snapshot !== null && !overview}
              >
                {!printable.active && layout.reservedCollections > 0 && (
                  <SubcollectionsPlaceholder
                    surface={surface}
                    layout={layout}
                    path={address.collection}
                    freezeTracks={inspection.open}
                  />
                )}
                {!printable.active && !result.loading && listing.collections.length > 0 && (
                  <Subcollections
                    surface={surface}
                    result={result}
                    layout={layout}
                    cards={collectionCards}
                    arrivals={arrivals}
                    createCard={
                      access.canCreateCollection && layout.parentPath === address.collection ? (
                        <NewCollectionCard
                          maxLength={COLLECTION_NAME_LIMIT}
                          onCreate={creation.create}
                        />
                      ) : (
                        <NewCollectionPlaceholder />
                      )
                    }
                    freezeTracks={inspection.open}
                  />
                )}
              </LibraryCollectionsRegion>
              {snapshot !== null &&
                address.searchQuery === undefined &&
                !address.hasActiveFilters && (
                  <FolderArchives collectionId={result.collection?.id ?? null} />
                )}
              <div
                ref={modelsRegion}
                className={cn(
                  "library-model-content flex flex-1 flex-col",
                  layout.awaiting && "max-sm:invisible",
                )}
              >
                {!overview && (
                  <div className="library-model-toolbar-wrap px-4 sm:px-6">
                    <LibraryToolbar
                      address={address}
                      status={{
                        ...statusCounts(printable.active ? undefined : result.total),
                        onIntent: catalogs.request,
                      }}
                      scope={{
                        showsScopeToggle: layout.showsScopeToggle && !printable.active,
                        includesSubfolders: pages.includeSubfolders,
                        disabled: result.loading,
                      }}
                      menu={menu}
                      moreActions={moreActions}
                      filters={filterButton}
                    />
                  </div>
                )}
                {modelsContent()}
              </div>
            </div>
          )}
        </LibraryScroller>
        <LibraryInspectorPane
          inspection={inspection}
          result={result}
          reading={surface.reading}
          canWrite={reader.isAuthenticated}
        />
        <CollectionCoverDialog cards={collectionCards} refresh={result.refresh} />
        {sharing && (
          <Suspense fallback={null}>
            <CollectionShareDialog collection={sharing} onClose={() => setSharing(null)} />
          </Suspense>
        )}
        <LibraryBatchActions
          selection={selection}
          result={result}
          tags={catalogs.tags}
          available={browsing}
          isAdmin={reader.isAdmin}
          onGroup={access.canCreateMultipart ? multipart.start : null}
        />
        <LibraryTagDialogs editors={tagEditors} tags={catalogs.tags} result={result} />
      </Localized>
    </ModelGalleryDrag>
  );
}
