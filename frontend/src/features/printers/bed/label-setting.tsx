import { useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useState } from "react";

import { DeferredDialog } from "@/components/deferred-dialog";
import { Button } from "@/components/ui/button";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import { bedLabelOptions } from "./queries";
import { useBedText } from "./text";

const BedLabelDialog = lazyImport(() =>
  import("./label-dialog").then((module) => ({ default: module.BedLabelDialog })),
);

/**
 * The label to stick on a printer that waits until someone clears its bed. One that is still
 * out there can be withdrawn after the printer stopped waiting.
 */
export function BedLabelSetting({
  printer,
}: {
  printer: Pick<PrinterRead, "id" | "name" | "operator_release_required">;
}) {
  const text = useBedText();
  const asks = printer.operator_release_required;
  const saved = useQuery({ ...bedLabelOptions(printer.id), enabled: !asks });
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  if (!asks && !saved.data) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
      <p className="min-w-0 max-w-prose flex-1 basis-64 text-sm">{text?.("label.how")}</p>
      <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)}>
        <Printer className="size-3.5" aria-hidden />
        {uiText("printer.bedLabel")}
      </Button>
      <DeferredDialog open={open} title={uiText("printer.bedLabel")} onClose={close}>
        <BedLabelDialog open={open} printer={printer} onClose={close} />
      </DeferredDialog>
    </div>
  );
}
