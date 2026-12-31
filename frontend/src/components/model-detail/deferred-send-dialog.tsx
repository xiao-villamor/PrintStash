import { useState, type ComponentProps } from "react";
import { CodeUnavailable } from "@/components/code-unavailable";
import { printDialogSize } from "@/components/print-dialog";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { useOnDemand } from "@/lib/lazy-component";
import { sendDialog } from "./send-dialog-loader";
import type { SendToButtons } from "./send-to-buttons";

type SendDialogProps = ComponentProps<typeof SendToButtons> & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  dialogTitle: string;
};

function OpenedSendDialog(props: SendDialogProps) {
  const [waited] = useState(() => sendDialog.loaded() === null);
  const code = useOnDemand(sendDialog);
  if (code.status === "ready") return <code.module.SendToButtons {...props} continues={waited} />;
  return (
    <Modal
      open={props.open}
      title={props.dialogTitle}
      onClose={() => props.onOpenChange(false)}
      {...printDialogSize}
    >
      {code.status === "failed" ? (
        <CodeUnavailable />
      ) : (
        <div aria-busy="true" className="h-full p-(--dialog-inset)">
          <Skeleton className="size-full" />
        </div>
      )}
    </Modal>
  );
}

/**
 * The send dialog, downloaded when it is first opened. It stays mounted afterwards,
 * because it owns submissions in flight, their receipts and the spool choice.
 */
export function DeferredSendDialog(props: SendDialogProps) {
  const [opened, setOpened] = useState(props.open);
  if (props.open && !opened) setOpened(true);
  return opened ? <OpenedSendDialog {...props} /> : null;
}
