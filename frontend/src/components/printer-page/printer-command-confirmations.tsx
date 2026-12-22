import { ConfirmModal } from "@/components/ui/confirm-modal";
import { uiText } from "@/lib/locale";
import type { PrinterCommands } from "./use-printer-commands";

/** The two commands that cost a print or a trip to the machine ask before they are sent. */
export function PrinterCommandConfirmations({
  commands: { pending, cancellation, emergency },
}: {
  commands: PrinterCommands;
}) {
  return (
    <>
      <ConfirmModal
        open={cancellation.open}
        onClose={cancellation.dismiss}
        onConfirm={cancellation.confirm}
        busy={pending === "job"}
        title={uiText("Cancel this print?")}
        description={uiText("The running print stops and can't be resumed.")}
        confirmLabel={uiText("Cancel print")}
      />
      <ConfirmModal
        open={emergency.open}
        onClose={emergency.dismiss}
        onConfirm={emergency.confirm}
        busy={emergency.sending}
        title={uiText("Emergency stop printer?")}
        description={uiText("This halts the printer immediately and requires a firmware restart.")}
        confirmLabel={uiText("Emergency stop")}
      />
    </>
  );
}
