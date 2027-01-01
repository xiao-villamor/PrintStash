import { holdOf } from "@/components/fleet-printer-state";
import type { FleetRows } from "@/features/printers/suggested-printer";
import { knownUiText, uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";

/** The printer the inspector prints and logs with, or none until one is free or chosen. */
export function InspectorPrinterChoice({
  printers,
  value,
  rows,
  disabled,
  onChange,
}: {
  printers: readonly PrinterRead[];
  value: number | undefined;
  rows: FleetRows | undefined;
  disabled: boolean;
  onChange: (id: number) => void;
}) {
  return (
    <label className="library-inspector-printer">
      <span>{uiText("Printer")}</span>
      <select
        value={value ?? ""}
        disabled={disabled}
        aria-label={uiText("Printer for printing and logging")}
        onChange={(event) => onChange(Number(event.target.value))}
      >
        {value === undefined && (
          <option value="" disabled>
            {uiText("Choose printer")}
          </option>
        )}
        {printers.map((printer) => (
          <option key={printer.id} value={printer.id}>
            {[
              printer.name,
              printer.status === "ready" ? null : knownUiText(printer.status),
              holdOf(printer, rows?.get(printer.id)),
            ]
              .filter(Boolean)
              .join(" · ")}
          </option>
        ))}
      </select>
    </label>
  );
}
