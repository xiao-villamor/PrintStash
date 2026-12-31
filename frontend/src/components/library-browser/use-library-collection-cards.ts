import { useRef, useState, type ComponentProps } from "react";
import type { CollectionCardAction } from "@/components/collection-card-editor";
import type { CollectionOverviewCard } from "@/components/collection-overview";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CollectionRead } from "@/types";
import type { LibraryNavigation } from "./use-library-navigation";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySelection } from "./use-library-selection";

type CardProps = Omit<
  ComponentProps<typeof CollectionOverviewCard>,
  "collection" | "compact" | "arriving"
>;

export type CollectionCards = ReturnType<typeof useCollectionCards>;

/** What each folder card offers: opening, selecting, and managing its name, cover and previews. */
export function useCollectionCards(
  reader: LibraryReader,
  { entry, snapshot, listing, ready, authority, onAuthorityRetired, refresh }: LibraryResult,
  navigation: LibraryNavigation,
  selection: LibrarySelection,
  onDropModel: CardProps["onDropModel"],
  onShare: (collection: CollectionRead) => void,
) {
  const { regenerateThumbnails } = useTaxonomyCommands();
  const [target, setTarget] = useState<{
    entry: LibraryEntry;
    id: number;
    action: CollectionCardAction;
  } | null>(null);
  const requests = useRef(new Map<number, number>());
  const manages = reader.isAuthenticated && !authority.authorizationChanged;
  function canManage(collection: CollectionRead, action: CollectionCardAction) {
    return (
      manages &&
      (action === "cover" ? reader.canEdit(collection) : reader.canAdminister(collection))
    );
  }
  async function regenerate(collection: CollectionRead) {
    const session = getSessionVersion();
    if (!canManage(collection, "cover") || requests.current.get(collection.id) === session) return;
    requests.current.set(collection.id, session);
    try {
      const { queued } = await regenerateThumbnails(collection.id);
      if (session === getSessionVersion()) {
        if (queued > 0) toast.success(uiText("collection.thumbnailsQueued", { count: queued }));
        else toast.info(uiText("collection.noThumbnailsQueued"));
      }
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    } finally {
      if (requests.current.get(collection.id) === session) requests.current.delete(collection.id);
    }
  }
  const managed =
    target?.entry === entry
      ? listing.collections.find(
          (collection) => collection.id === target.id && canManage(collection, target.action),
        )
      : undefined;
  return {
    editingCover: target?.action === "cover" ? managed : undefined,
    closeEditor: () => setTarget(null),
    propsFor(collection: CollectionRead): CardProps {
      const { id } = collection;
      return {
        authorizationRevision: snapshot?.authorizationRevision,
        onAuthorityRetired,
        previewsReady: ready,
        previewSource: snapshot?.previewSource,
        onSelect: navigation.openCollection,
        onIntent: navigation.prefetchFolder,
        onDropModel,
        selectable: selection.active,
        selected: selection.collectionRows.has(id),
        onToggleSelect: reader.isAuthenticated ? selection.toggleCollection : undefined,
        onRename: canManage(collection, "rename")
          ? () => setTarget({ entry, id, action: "rename" })
          : undefined,
        onEditCover: canManage(collection, "cover")
          ? () => setTarget({ entry, id, action: "cover" })
          : undefined,
        onShare: canManage(collection, "cover") ? () => onShare(collection) : undefined,
        onRegenerateThumbnails: canManage(collection, "cover")
          ? () => void regenerate(collection)
          : undefined,
        renaming: managed?.id === id && target?.action === "rename",
        onRenameEnd(saved) {
          setTarget((current) =>
            current?.entry === entry && current.id === id && current.action === "rename"
              ? null
              : current,
          );
          if (saved) void refresh();
        },
      };
    },
  };
}
