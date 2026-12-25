import { CollectionCoverEditor } from "@/components/collection-card-editor";
import type { LibraryResult } from "./use-library-result";
import type { CollectionCards } from "./use-library-collection-cards";

export function CollectionCoverDialog({
  cards: { editingCover, closeEditor },
  refresh,
}: {
  cards: CollectionCards;
  refresh: LibraryResult["refresh"];
}) {
  if (!editingCover) return null;
  return (
    <CollectionCoverEditor
      key={editingCover.id}
      collection={editingCover}
      onClose={closeEditor}
      onSaved={() => {
        closeEditor();
        void refresh();
      }}
    />
  );
}
