import { useQuery } from "@tanstack/react-query";

import type { PrinterRead } from "@/types";
import { BedLabelButton } from "./label-button";
import { bedLabelOptions } from "./queries";
import { useBedText } from "./text";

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
  if (!asks && !saved.data) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
      <p className="min-w-0 max-w-prose flex-1 basis-64 text-sm">{text?.("label.how")}</p>
      <BedLabelButton printer={printer} size="sm" />
    </div>
  );
}
