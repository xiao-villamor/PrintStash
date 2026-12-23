import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { uiText } from "@/lib/locale";
import type { PrinterFileStart } from "./use-printer-file-start";

function FeedChoice({ plates, feeds }: Pick<PrinterFileStart, "plates" | "feeds">) {
  if (plates.isPending)
    return (
      <div className="grid gap-2" role="status" aria-label={uiText("Loading sliced plates…")}>
        <Skeleton className="h-5 w-40" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-9 w-full" />
      </div>
    );
  if (plates.isError)
    return (
      <ErrorState
        title={uiText("Couldn’t load sliced plates")}
        message={uiText("Feed choices need the file’s plate details.")}
        onRetry={() => void plates.refetch()}
        retrying={plates.isFetching}
      />
    );
  return (
    feeds.fields ?? (
      <p className="text-sm text-muted-foreground">
        {uiText("The printer uses the filament it has loaded.")}
      </p>
    )
  );
}

/** Which loaded filament each colour of a sliced project prints with. */
export function PrinterFileStartDialog({
  fileStart: { target, startingId, plates, feeds, dismiss, confirm },
}: {
  fileStart: PrinterFileStart;
}) {
  return (
    <Modal
      open={target !== null}
      onClose={dismiss}
      title={uiText("Start printer file")}
      description={target?.remote_filename}
      dismissible={startingId === null}
      footer={
        target && (
          <>
            <Button variant="outline" disabled={startingId !== null} onClick={dismiss}>
              {uiText("Cancel")}
            </Button>
            <Button
              disabled={feeds.invalid || plates.isPending || plates.isError}
              loading={startingId === target.id}
              onClick={confirm}
            >
              {uiText("Start")}
            </Button>
          </>
        )
      }
    >
      <FeedChoice plates={plates} feeds={feeds} />
    </Modal>
  );
}
