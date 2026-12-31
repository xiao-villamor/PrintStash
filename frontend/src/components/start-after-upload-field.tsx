import { PrintConfirmationField } from "@/components/queue-composer";
import { startsOnItsScreen } from "@/features/printers/bambu/starts-on-its-screen";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";

/** The choice to start after an upload, with the reason when it is not offered. */
export function StartAfterUploadField({
  printers,
  occupiedReason,
  checked,
  disabled,
  onChange,
}: {
  printers: readonly PrinterRead[];
  occupiedReason: string | null;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  const canStart = printers.every((printer) => printer.capabilities.can_start);
  const newlyRefused = occupiedReason !== null && !checked;
  return (
    <PrintConfirmationField
      label={uiText("Start after upload")}
      ariaLabel={uiText("Start print immediately")}
      checked={checked}
      onChange={onChange}
      disabled={!printers.length || !canStart || newlyRefused || disabled}
    >
      <span className="block text-xs leading-relaxed text-muted-foreground">
        {uiText("Off by default. When enabled, selected printers begin printing after upload.")}
      </span>
      {!checked && printers.some(startsOnItsScreen) && (
        <span className="block text-xs leading-relaxed text-foreground">
          {uiText("printers.startOnItsScreen")}
        </span>
      )}
      {!canStart && (
        <span className="block text-xs text-warning">
          {uiText("Remove upload-only printers to enable this option.")}
        </span>
      )}
      {newlyRefused && <span className="block text-xs text-warning">{occupiedReason}</span>}
    </PrintConfirmationField>
  );
}
