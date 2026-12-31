import type { ReactNode } from "react";
import { LibraryCardFill } from "@/components/library-card-placeholder";
import { LibraryItems } from "@/components/library-items";
import { ModelCard } from "@/components/model-card";
import { MultipartModelCard } from "@/components/multipart-model-card";
import type { LibraryArrivals } from "./use-library-arrivals";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibraryModelCards } from "./use-library-model-cards";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/**
 * One grid across folders: a Model shown in both (subfolders included) keeps
 * its card, thumbnail and state instead of every card being rebuilt on each
 * navigation. The surrounding content reveal settles the committed visit as one
 * surface.
 */
export function LibraryModelGrid({
  surface: { content, renderers, compact },
  result: { listing, total },
  arrivals: { identity, entering, arriving },
  inspection,
  cards,
  children,
}: {
  surface: LibrarySurface;
  result: LibraryResult;
  arrivals: LibraryArrivals;
  inspection: LibraryInspection;
  cards: LibraryModelCards;
  children: ReactNode;
}) {
  return (
    <div className={compact ? "p-3" : "px-4 pb-4 pt-3 sm:px-6 sm:pb-6"}>
      <LibraryItems
        items={listing.items}
        itemKey={(item) =>
          item.kind === "model" ? `/models/${item.value.id}` : `/multipart-models/${item.value.id}`
        }
        renderItem={(item) => (
          <LibraryCardFill identity={identity} animateOnMount={entering}>
            {item.kind === "multipart" ? (
              <MultipartModelCard
                key={`multipart-${item.value.id}`}
                {...cards.multipart(item.value)}
                arriving={arriving.has(`p:${item.value.id}`)}
              />
            ) : (
              <ModelCard
                key={item.value.id}
                {...cards.model(item.value)}
                arriving={arriving.has(`m:${item.value.id}`)}
              />
            )}
          </LibraryCardFill>
        )}
        scrollRef={content}
        readingRenderers={renderers}
        readingId="models"
        expectedCount={total}
        layout="grid"
        freezeInspectorTracks={inspection.open}
        onInspectorDockChange={inspection.receiveDock}
        preferredInspectorWidth={inspection.preferredWidth}
        estimateSize={compact ? 290 : 250}
        compact={compact}
      />
      {children}
    </div>
  );
}
