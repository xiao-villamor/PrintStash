import { Suspense } from "react";
import { Button } from "@/components/ui/button";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { LibrarySelection } from "./use-library-selection";
import type { LibraryListing } from "./use-library-snapshot";

const SelectMatching = lazyImport(() =>
  import("./select-matching").then((module) => ({ default: module.SelectMatching })),
);

/**
 * Selection controls float over the top of the content: entering selection mode
 * never moves the item that was just pressed.
 */
export function LibrarySelectionBar({
  selection,
  listing,
  offersItems,
}: {
  selection: LibrarySelection;
  listing: LibraryListing;
  offersItems: boolean;
}) {
  if (!selection.active) return null;
  return (
    <div className="sticky top-0 z-20 h-0">
      <div className="absolute inset-x-0 top-0 flex min-h-14 flex-wrap items-center gap-3 border-b border-border bg-muted px-4 py-2 text-xs sm:px-6">
        <span className="font-mono text-muted-foreground">
          {uiText("{value1} selected", { value1: String(selection.count) })}
        </span>
        {offersItems && (
          <>
            <button
              type="button"
              onClick={selection.selectVisible}
              className="inline-flex min-h-6 items-center font-medium text-primary hover:underline"
            >
              {uiText("Select all on screen (")}
              {listing.models.length + listing.multipartModels.length + listing.collections.length})
            </button>
            <Suspense
              fallback={
                <span className="inline-flex min-h-6 items-center font-medium text-primary opacity-50">
                  {uiText("library.selectAllMatching")}
                </span>
              }
            >
              <SelectMatching
                entry={selection.entry}
                params={selection.params}
                onMatches={selection.selectMatches}
              />
            </Suspense>
          </>
        )}
        <Button size="xs" variant="outline" onClick={selection.clear}>
          {uiText("Done")}
        </Button>
      </div>
    </div>
  );
}
