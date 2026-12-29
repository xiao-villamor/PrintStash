import { Checkbox } from "@/components/ui/checkbox";
import { uiText } from "@/lib/locale";
import { asksForBedRelease } from "@/lib/printer-providers";
import type { PrinterProvider } from "@/types";

export function PrinterReleaseChoice({
  provider,
  checked,
  onChange,
  disabled,
}: {
  provider: PrinterProvider;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled: boolean;
}) {
  if (!asksForBedRelease(provider)) return null;
  return (
    <label className="flex min-h-9 cursor-action select-none items-center gap-3 text-field font-medium has-[:disabled]:text-muted-foreground">
      <Checkbox className="shrink-0" checked={checked} onChange={onChange} disabled={disabled} />
      {uiText("printers.waitForPartRemoval")}
    </label>
  );
}
