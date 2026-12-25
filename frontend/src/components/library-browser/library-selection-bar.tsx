import { Button } from "@/components/ui/button";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { LibrarySelection } from "./use-library-selection";
import type { LibraryListing } from "./use-library-snapshot";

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
            <SelectMatching selection={selection} />
          </>
        )}
        <Button size="xs" variant="outline" onClick={selection.clear}>
          {uiText("Done")}
        </Button>
      </div>
    </div>
  );
}

function SelectMatching({ selection }: { selection: LibrarySelection }) {
  const read = selection.matchingRead;
  const reading = read?.status === "reading";
  const progress = read !== null &&
    read.total !== null && { count: formatNumber(read.count), total: formatNumber(read.total) };
  const link = "inline-flex min-h-6 items-center font-medium text-primary hover:underline";
  function press() {
    if (read === null) void selection.selectMatching();
    else if (read.status === "interrupted") void selection.resumeMatching();
  }
  return (
    <>
      {read?.status === "interrupted" && (
        <span className="text-muted-foreground tabular-nums">
          {progress
            ? uiText("library.matchingStoppedAt", progress)
            : uiText("library.matchingStopped")}
        </span>
      )}
      <button
        type="button"
        onClick={press}
        aria-disabled={reading || undefined}
        className={cn(link, "tabular-nums aria-disabled:no-underline aria-disabled:opacity-50")}
      >
        {read === null
          ? uiText("library.selectAllMatching")
          : !reading
            ? uiText("library.continueMatching")
            : progress
              ? uiText("library.matchingProgress", progress)
              : uiText("Selecting…")}
      </button>
      {read !== null && (
        <button type="button" onClick={selection.cancelMatching} className={link}>
          {uiText("Cancel")}
        </button>
      )}
    </>
  );
}
