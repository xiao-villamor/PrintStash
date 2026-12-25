import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { uiText } from "@/lib/locale";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/** What went wrong with the listing or the reader's place in it, and how to try again. */
export function LibraryNotices({
  result: { snapshot, authority, error, failedReads, refused, refresh, refreshing },
  reading,
  onLeave,
}: {
  result: LibraryResult;
  reading: LibrarySurface["reading"];
  onLeave: () => void;
}) {
  const canReread = !refused && failedReads.length > 0;
  function retry() {
    if (refreshing) void (snapshot ? reading.refresh(refresh) : refresh());
    else for (const read of failedReads) void read.refetch();
  }
  return (
    <>
      {reading.status === "reset" && (
        <p role="status" className="mx-6 mt-4 rounded-md border border-border bg-muted p-3 text-sm">
          {uiText("library.readingPositionReset")}
        </p>
      )}
      {authority.error && (
        <div
          role="status"
          className="mx-6 mt-4 flex items-center justify-between gap-3 rounded-md border border-border p-3 text-sm"
        >
          <p>{uiText("library.authorityCheckFailed")}</p>
          <Button
            variant="outline"
            size="sm"
            loading={authority.checking}
            onClick={() => void authority.recheck()}
          >
            {uiText("library.checkAgain")}
          </Button>
        </div>
      )}
      {error && (
        <ErrorState
          className="mx-4 mt-4 sm:mx-6"
          message={
            refused ? (
              uiText("library.collectionUnavailableHelp")
            ) : (
              <>
                {uiText("Could not load Models.")}{" "}
                <span className="text-muted-foreground">{error}</span>
              </>
            )
          }
          actions={
            refused ? (
              <Button variant="outline" size="sm" className="shrink-0" onClick={onLeave}>
                {uiText("aiSearch.backToLibrary")}
              </Button>
            ) : undefined
          }
          retryLabel={uiText("Retry")}
          retrying={refreshing?.status === "pending" || failedReads.some((read) => read.isFetching)}
          onRetry={refreshing || canReread ? retry : undefined}
        />
      )}
    </>
  );
}
