import type { MatchingItems } from "@/features/library/matching-items";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { LibraryPages } from "./use-library-pages";
import { useMatchingSelection } from "./use-matching-selection";

/** Reads every item of the current filters into the selection; unmounting drops the read. */
export function SelectMatching({
  entry,
  params,
  onMatches,
}: {
  entry: LibraryEntry;
  params: LibraryPages["params"];
  onMatches: (matches: MatchingItems) => void;
}) {
  const {
    matchingRead: read,
    selectMatching,
    resumeMatching,
    cancelMatching,
  } = useMatchingSelection(entry, params, onMatches);
  const reading = read?.status === "reading";
  const progress = read !== null &&
    read.total !== null && { count: formatNumber(read.count), total: formatNumber(read.total) };
  const link = "inline-flex min-h-6 items-center font-medium text-primary hover:underline";
  function press() {
    if (read === null) void selectMatching();
    else if (read.status === "interrupted") void resumeMatching();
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
        <button type="button" onClick={cancelMatching} className={link}>
          {uiText("Cancel")}
        </button>
      )}
    </>
  );
}
