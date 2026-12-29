import type { RefObject } from "react";
import { LibraryCollectionsRegion } from "@/components/library-collections-region";
import { NewCollectionCard, NewCollectionPlaceholder } from "@/components/new-collection-card";
import type { LibraryFolderLayout } from "./library-folder-layout";
import { Subcollections, SubcollectionsPlaceholder } from "./library-subcollections";
import { COLLECTION_NAME_LIMIT, type CollectionCreation } from "./use-collection-creation";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryArrivals } from "./use-library-arrivals";
import type { CollectionCards } from "./use-library-collection-cards";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/** The folders above the Models. `creation` is null where this account may not add one. */
export function LibraryFolderRegion({
  hidden,
  followingContent,
  surface,
  result,
  layout,
  cards,
  arrivals,
  address,
  creation,
  freezeTracks,
}: {
  hidden: boolean;
  followingContent: RefObject<HTMLDivElement | null>;
  surface: LibrarySurface;
  result: LibraryResult;
  layout: LibraryFolderLayout;
  cards: CollectionCards;
  arrivals: LibraryArrivals;
  address: LibraryAddress;
  creation: CollectionCreation | null;
  freezeTracks: boolean;
}) {
  const reserved = !hidden && layout.reservedCollections > 0;
  const listed = !hidden && !result.loading && result.listing.collections.length > 0;
  return (
    <LibraryCollectionsRegion
      followingContent={followingContent}
      present={reserved || listed}
      enabled={result.snapshot !== null && !layout.overview}
    >
      {reserved && (
        <SubcollectionsPlaceholder
          surface={surface}
          layout={layout}
          path={address.collection}
          freezeTracks={freezeTracks}
        />
      )}
      {listed && (
        <Subcollections
          surface={surface}
          result={result}
          layout={layout}
          cards={cards}
          arrivals={arrivals}
          createCard={
            creation && layout.parentPath === address.collection ? (
              <NewCollectionCard maxLength={COLLECTION_NAME_LIMIT} onCreate={creation.create} />
            ) : (
              <NewCollectionPlaceholder />
            )
          }
          freezeTracks={freezeTracks}
        />
      )}
    </LibraryCollectionsRegion>
  );
}
