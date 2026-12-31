import { useId, type ReactNode } from "react";
import { FolderPlus, Upload } from "lucide-react";
import { CollectionHeaderTags } from "@/components/collection-header-tags";
import { CollectionReadme } from "@/components/collection-readme";
import { Button } from "@/components/ui/button";
import { MultipartSet } from "@/components/ui/multipart-set";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { parseApiError } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { CollectionRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import type { LibraryFolderLayout } from "./library-folder-layout";
import { CollectionHeaderSkeleton } from "./library-skeletons";
import { warmUploadModal } from "./upload-modal-loader";
import type { LibraryAccess } from "./use-library-access";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryResult } from "./use-library-result";
import "../library-header.css";

/** The pane owns breakpoints: an open outliner also consumes horizontal room. */
export function LibraryHeader({
  inFolder,
  compact,
  identity,
  children,
}: {
  inFolder: boolean;
  compact: boolean;
  identity: ReactNode;
  children: ReactNode;
}) {
  return (
    <div
      className="library-collection-header px-4 sm:px-6"
      data-folder={inFolder ? true : undefined}
    >
      <div className="flex min-w-0 flex-wrap items-start gap-x-2 gap-y-2 sm:justify-between sm:gap-x-4 sm:gap-y-1">
        <div
          className={`library-collection-identity min-w-0 flex-[1_1_100%] @2xl/library:flex-1 ${compact ? "max-sm:flex-[1_1_7rem]" : ""}`}
        >
          {identity}
        </div>
        {children}
      </div>
    </div>
  );
}

/** What the folder holds, its tags and its description. */
export function CollectionMeta({
  reader,
  address,
  destination,
  result: { collection, listing, total, hasMultipart, loading, ready },
  layout,
}: {
  reader: LibraryReader;
  address: LibraryAddress;
  destination: LibraryDestination;
  result: LibraryResult;
  layout: LibraryFolderLayout;
}) {
  const { replaceCollectionTags } = useTaxonomyCommands();
  async function saveTags(folder: CollectionRead, tags: string[], base: EditingBase) {
    const session = getSessionVersion();
    try {
      const confirmed = await replaceCollectionTags(folder.id, tags, base);
      toast.success(uiText("Tags updated for {value1}", { value1: String(folder.name) }));
      return confirmed;
    } catch (error) {
      if (session === getSessionVersion() && parseApiError(error).status !== 412)
        toast.error(error);
      throw error;
    }
  }
  return (
    <div className="library-collection-meta flex flex-wrap items-center">
      <div className="library-collection-counts contents">
        {layout.overview && !collection && (
          <span className="library-meta-part">
            {uiText("library.header.collections", { count: listing.collections.length })}
          </span>
        )}
        {collection && collection.child_count > 0 && (
          <span className="library-meta-part">
            {uiText("library.header.collections", { count: collection.child_count })}
          </span>
        )}
        {total !== undefined && (collection?.path ?? null) === address.collection && (
          <span className="library-meta-part">
            {collection && (address.searchQuery || address.narrowed)
              ? uiText("library.header.filteredCount", {
                  count: total,
                  total: collection.model_count,
                })
              : uiText(hasMultipart ? "library.header.items" : "counts.models", { count: total })}
          </span>
        )}
      </div>
      {collection && (
        <>
          <CollectionHeaderTags
            key={`tags:${collection.id}`}
            collection={collection}
            canEdit={reader.canEdit(collection)}
            onSave={(tags, base) => saveTags(collection, tags, base)}
          />
          <CollectionReadme
            key={collection.id}
            collectionId={collection.id}
            base={collection}
            compact
            hasReadme={collection.has_readme}
            canEdit={reader.canEdit(collection)}
            disabled={!ready}
          />
        </>
      )}
      {loading && (address.collection !== null || layout.awaiting) && (
        <CollectionHeaderSkeleton hasDescription={destination.resolved?.has_readme} />
      )}
    </div>
  );
}

/** Creating a folder or a set, and uploading, from the open folder. */
export function LibraryHeaderActions({
  access,
  layout,
  onNewCollection,
  onNewMultipart,
  onUpload,
}: {
  access: LibraryAccess;
  layout: LibraryFolderLayout;
  onNewCollection: () => void;
  onNewMultipart: () => void;
  onUpload: () => void;
}) {
  const { t } = useI18n();
  const viewOnlyHelp = useId();
  return (
    <>
      {!layout.showsCreateCard && !access.deniesCreation && (
        <Button
          variant="outline"
          size="xs"
          className={cn(
            "shrink-0 @max-[40rem]/library:size-11 @max-[40rem]/library:p-0 @3xl/library:h-8",
            layout.awaiting && "max-sm:hidden",
          )}
          disabled={!access.canCreateCollection}
          title={
            access.administersFolder
              ? uiText("Create a collection")
              : uiText("Admin access required for this collection")
          }
          onClick={onNewCollection}
        >
          <FolderPlus className="h-4 w-4" aria-hidden />
          <span className="@max-[40rem]/library:sr-only">{uiText("New collection")}</span>
        </Button>
      )}
      {access.canCreateMultipart && (
        <Button
          variant="outline"
          size="xs"
          className="shrink-0 @max-[40rem]/library:size-11 @max-[40rem]/library:p-0 @3xl/library:h-8"
          title={t("multipart.new")}
          onClick={onNewMultipart}
        >
          <MultipartSet className="h-4 w-4" aria-hidden />
          <span className="@max-[40rem]/library:sr-only">{t("multipart.new")}</span>
        </Button>
      )}
      {access.deniesUpload ? (
        <span className="shrink-0 self-center text-sm text-muted-foreground">
          <span aria-describedby={viewOnlyHelp} title={uiText("library.viewOnlyHelp")}>
            {uiText("library.viewOnly")}
          </span>
          <span id={viewOnlyHelp} className="sr-only">
            {uiText("library.viewOnlyHelp")}
          </span>
        </span>
      ) : (
        <Button
          onPointerEnter={access.canUpload ? warmUploadModal : undefined}
          onFocus={warmUploadModal}
          onClick={onUpload}
          disabled={!access.canUpload}
          title={
            access.canUpload
              ? uiText("Upload artifacts")
              : uiText("Sign in and get edit access to upload")
          }
          className="shrink-0 @max-[40rem]/library:ml-auto @max-[40rem]/library:h-11 @max-[23rem]/library:px-2 @3xl/library:h-8 @3xl/library:text-xs"
        >
          <Upload className="size-4 @max-[23rem]/library:hidden" aria-hidden />
          {uiText("Upload")}
        </Button>
      )}
    </>
  );
}
