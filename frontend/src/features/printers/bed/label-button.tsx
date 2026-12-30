import { QrCode } from "lucide-react";
import { useState } from "react";

import { DeferredDialog } from "@/components/deferred-dialog";
import { Button } from "@/components/ui/button";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";

const BedLabelDialog = lazyImport(() =>
  import("./label-dialog").then((module) => ({ default: module.BedLabelDialog })),
);

/** Opens the label of a printer, to make it, print it or withdraw it. */
export function BedLabelButton({
  printer,
  size,
}: {
  printer: Pick<PrinterRead, "id" | "name">;
  size: "xs" | "sm";
}) {
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  return (
    <>
      <Button type="button" size={size} variant="outline" onClick={() => setOpen(true)}>
        <QrCode className="size-4" aria-hidden />
        {uiText("printer.bedLabel")}
      </Button>
      <DeferredDialog open={open} title={uiText("printer.bedLabel")} onClose={close}>
        <BedLabelDialog open={open} printer={printer} onClose={close} />
      </DeferredDialog>
    </>
  );
}
