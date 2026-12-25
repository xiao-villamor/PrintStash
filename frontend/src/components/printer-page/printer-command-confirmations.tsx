import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { emergencyStopFailure } from "./use-emergency-stop";
import type { PrinterCommands } from "./use-printer-commands";

function EmergencyStopConfirmation({
  emergency: { open, sending, error, dismiss, confirm },
}: {
  emergency: PrinterCommands["emergency"];
}) {
  return (
    <ConfirmModal
      open={open}
      onClose={dismiss}
      onConfirm={() => void confirm()}
      busy={sending}
      title={uiText("Emergency stop printer?")}
      description={uiText("This halts the printer immediately and requires a firmware restart.")}
      cancelLabel={error ? uiText("Close") : undefined}
      confirmLabel={error ? uiText("Retry") : uiText("Emergency stop")}
    >
      {sending && (
        <p role="status" className="text-sm text-muted-foreground">
          {uiText("Sending command…")}
        </p>
      )}
      {error && (
        <ErrorState
          message={
            <>
              <p className="font-medium">{emergencyStopFailure()}</p>
              <p>{userMessage(error)}</p>
            </>
          }
        />
      )}
    </ConfirmModal>
  );
}

/**
 * The questions asked before a command that cannot be taken back. Cancelling needs to know
 * what the printer is doing. The emergency stop does not.
 */
export function PrinterCommandConfirmations({
  commands: { pending, cancellation, emergency },
  blockReason,
}: {
  commands: PrinterCommands;
  blockReason: string | null;
}) {
  return (
    <>
      <ConfirmModal
        open={cancellation.open}
        onClose={cancellation.dismiss}
        onConfirm={cancellation.confirm}
        busy={pending === "job"}
        confirmDisabled={blockReason !== null}
        title={uiText("Cancel this print?")}
        description={uiText("The running print stops and can't be resumed.")}
        confirmLabel={uiText("Cancel print")}
      >
        {blockReason && <p className="text-sm text-warning">{blockReason}</p>}
      </ConfirmModal>
      <EmergencyStopConfirmation emergency={emergency} />
    </>
  );
}
