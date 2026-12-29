import { lazy, Suspense } from "react";
import type { CollectionRead } from "@/types";

const CollectionShareDialog = lazy(() =>
  import("@/components/collection-share-dialog").then((module) => ({
    default: module.CollectionShareDialog,
  })),
);

export function LibraryCollectionShare({
  collection,
  onClose,
}: {
  collection: CollectionRead | null;
  onClose: () => void;
}) {
  if (!collection) return null;
  return (
    <Suspense fallback={null}>
      <CollectionShareDialog collection={collection} onClose={onClose} />
    </Suspense>
  );
}
