import { useCallback, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { CollectionOverviewCard } from "@/components/collection-overview";
import { LibraryCardFill } from "@/components/library-card-placeholder";
import { LibraryItems } from "@/components/library-items";
import { NewCollectionPlaceholder } from "@/components/new-collection-card";
import { Button } from "@/components/ui/button";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { LibraryFolderLayout } from "./library-folder-layout";
import type { LibraryArrivals } from "./use-library-arrivals";
import type { CollectionCards } from "./use-library-collection-cards";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

const COMPACT_COLLECTION_HEIGHT = 84;

function CollectionStrip({
  total,
  overview,
  hasCreateCard = false,
  restoreIndex = -1,
  resetKey,
  children,
}: {
  total: number;
  overview: boolean;
  hasCreateCard?: boolean;
  restoreIndex?: number;
  resetKey: string;
  children: (
    singleRow: boolean,
    onColumns: (columns: number, rowWidth: number) => void,
    visibleCount: number,
  ) => ReactNode;
}) {
  useUiLocale();
  const [expandedFor, setExpandedFor] = useState<string | null>(null);
  const [{ columns: rowSize, width: rowWidth }, setRowFit] = useState({ columns: 4, width: 0 });
  const updateRowFit = useCallback((columns: number, width: number) => {
    setRowFit((previous) =>
      previous.columns === columns && previous.width === width ? previous : { columns, width },
    );
  }, []);
  const expanded = expandedFor === resetKey || (restoreIndex > 0 && rowWidth === 0);
  const visibleInRow = hasCreateCard ? Math.max(1, rowSize - 1) : rowSize;
  if (!overview && !expanded && restoreIndex >= visibleInRow) setExpandedFor(resetKey);
  const hidden = Math.max(0, total - visibleInRow);
  return (
    <>
      {!overview && (
        <div
          className={`mb-2.5 flex min-h-6 items-center justify-between gap-3 ${total === 1 ? "max-sm:sr-only" : ""}`}
          style={rowWidth > 0 ? { maxWidth: rowWidth } : undefined}
        >
          <h2 className="text-xs font-medium text-foreground">
            {uiText("Library")} <span className="font-mono font-normal">{total}</span>
          </h2>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            aria-expanded={expanded}
            aria-hidden={!expanded && hidden === 0 ? true : undefined}
            tabIndex={!expanded && hidden === 0 ? -1 : undefined}
            onClick={() => setExpandedFor(expanded ? null : resetKey)}
            className={`h-6 transition-opacity duration-press ease-out max-sm:h-11 pointer-coarse:h-11 ${!expanded && hidden === 0 ? "pointer-events-none opacity-0" : "opacity-100"}`}
          >
            {expanded
              ? uiText("Show fewer")
              : uiText("library.collectionsHidden", { count: Math.max(hidden, 1) })}
            <ChevronDown aria-hidden className={`h-3.5 w-3.5 ${expanded ? "rotate-180" : ""}`} />
          </Button>
        </div>
      )}
      {children(
        !overview && !expanded && (!hasCreateCard || rowSize > 1),
        updateRowFit,
        overview || expanded ? total : Math.min(total, visibleInRow),
      )}
    </>
  );
}

/** Hold the strip's place while the first folder's children load. */
export function SubcollectionsPlaceholder({
  surface: { content, renderers, compact },
  layout,
  path,
  freezeTracks,
}: {
  surface: LibrarySurface;
  layout: LibraryFolderLayout;
  path: string | null;
  freezeTracks: boolean;
}) {
  return (
    <section
      className="library-subcollections library-loading-placeholder mx-4 sm:mx-6"
      aria-hidden
    >
      <CollectionStrip
        total={layout.reservedCollections}
        overview={false}
        hasCreateCard={layout.showsCreateCard}
        resetKey={path ?? ""}
      >
        {(singleRow, onColumns, visibleCount) => (
          <LibraryItems
            items={[
              ...Array.from({ length: visibleCount }, (_, index) => index),
              ...(layout.showsCreateCard ? ["create" as const] : []),
            ]}
            itemKey={(index) => `collection-placeholder:${index}`}
            renderItem={(index) =>
              index === "create" ? (
                <NewCollectionPlaceholder />
              ) : (
                <div className="library-collection-placeholder" />
              )
            }
            scrollRef={content}
            readingRenderers={renderers}
            readingId="collections-placeholder"
            layout="grid"
            freezeInspectorTracks={freezeTracks}
            compact={compact}
            estimateSize={COMPACT_COLLECTION_HEIGHT}
            virtualize={false}
            singleRow={singleRow}
            onColumnsChange={onColumns}
          />
        )}
      </CollectionStrip>
    </section>
  );
}

/**
 * The open folder's own folders, above its Models or as the whole overview.
 *
 * One row, expandable per folder. The strip owns its column count, so a width
 * change renders this strip only. It starts with one column until its first
 * measurement; a folder that Back must restore is mounted even when it sits
 * outside the resting row, before the reader's offset is restored. The "N more"
 * control stays mounted and fades, so it neither pops in at rest nor trails the
 * pane's motion.
 */
export function Subcollections({
  surface: { content, renderers, reading, compact },
  result: { snapshot, listing, collection: displayed },
  layout: { overview, showsCreateCard },
  cards,
  arrivals,
  createCard,
  freezeTracks,
}: {
  surface: LibrarySurface;
  result: LibraryResult;
  layout: LibraryFolderLayout;
  cards: CollectionCards;
  arrivals: LibraryArrivals;
  createCard: ReactNode;
  freezeTracks: boolean;
}) {
  const { collections } = listing;
  const path = (snapshot === null ? null : displayed?.path) ?? "";
  return (
    <section
      className={`library-subcollections mx-4 sm:mx-6 ${overview ? "library-subcollections-overview" : ""}`}
      aria-label={uiText("Library")}
    >
      <CollectionStrip
        total={collections.length}
        overview={overview}
        restoreIndex={
          reading.restoringKey
            ? collections.findIndex(
                (collection) => `collection:${collection.id}` === reading.restoringKey,
              )
            : undefined
        }
        hasCreateCard={showsCreateCard}
        resetKey={path}
      >
        {(singleRow, onColumns, visibleCount) => (
          <LibraryItems
            key={`collections:${path}`}
            items={[
              ...collections.slice(0, visibleCount),
              ...(showsCreateCard ? ["create" as const] : []),
            ]}
            itemKey={(collection) =>
              collection === "create" ? "create-collection" : `collection:${collection.id}`
            }
            renderItem={(collection) =>
              collection === "create" ? (
                createCard
              ) : (
                <LibraryCardFill
                  identity={arrivals.identity}
                  animateOnMount={arrivals.entering}
                  className="library-collection-reveal"
                >
                  <CollectionOverviewCard
                    collection={collection}
                    compact={!overview}
                    arriving={arrivals.arriving.has(`c:${collection.id}`)}
                    {...cards.propsFor(collection)}
                  />
                </LibraryCardFill>
              )
            }
            scrollRef={content}
            readingRenderers={renderers}
            readingId="collections"
            layout="grid"
            freezeInspectorTracks={freezeTracks}
            compact={!overview && compact}
            estimateSize={overview ? 266 : COMPACT_COLLECTION_HEIGHT}
            singleRow={singleRow}
            onColumnsChange={onColumns}
          />
        )}
      </CollectionStrip>
    </section>
  );
}
