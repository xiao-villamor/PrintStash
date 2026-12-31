import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import type { LastFailure } from "@/components/use-failed-destination";
import type { FailedDestination } from "@/lib/api/fleet";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";

export function FailedDestinationNote({ failed, unread }: Pick<LastFailure, "failed" | "unread">) {
  if (unread)
    return (
      <ErrorState
        title={uiText("queue.failureUnread")}
        message={userMessage(unread.error)}
        onRetry={unread.retry}
        retrying={unread.retrying}
      />
    );
  if (!failed) return null;
  return (
    <p role="status" className="text-sm text-warning">
      {failed.printer
        ? uiText("queue.lastFailedOn", { printer: failed.printer.name })
        : uiText("queue.lastFailedHidden")}
    </p>
  );
}

/** Asks before a file that failed on one printer goes to another. */
export function ElsewhereConfirmation({
  open,
  failed,
  destinations,
  onClose,
  onConfirm,
}: {
  open: boolean;
  failed: FailedDestination | null;
  destinations: readonly string[];
  onClose: () => void;
  onConfirm: () => void;
}) {
  const destination = destinations.join(", ") || uiText("queue.anyPrinter");
  return (
    <ConfirmModal
      open={open && failed !== null}
      onClose={onClose}
      onConfirm={onConfirm}
      title={uiText("queue.elsewhereTitle")}
      description={
        failed?.printer
          ? uiText("queue.elsewhereDetail", { printer: failed.printer.name, destination })
          : uiText("queue.elsewhereHidden", { destination })
      }
      confirmLabel={uiText("queue.elsewhereConfirm")}
    />
  );
}
