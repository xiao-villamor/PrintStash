import type { ReactNode } from "react";
import { X } from "lucide-react";
import { holdOf } from "@/components/fleet-printer-state";
import { Button } from "@/components/ui/button";
import { OptionPicker } from "@/components/ui/option-picker";
import type { FleetRows } from "@/features/printers/suggested-printer";
import { Link } from "@/lib/link";
import { knownUiText, uiText } from "@/lib/locale";
import { providerLabel } from "@/lib/printer-providers";
import type { CompatibilityRead, PrinterRead } from "@/types";

function printerFacts(printer: PrinterRead, rows: FleetRows | undefined) {
  return [
    providerLabel(printer),
    knownUiText(printer.status),
    holdOf(printer, rows?.get(printer.id)),
  ];
}

function deliveryAbility(printer: PrinterRead, allowed: boolean) {
  if (!printer.access.can_print) return uiText("No print access");
  if (!printer.capabilities.can_upload) return uiText("Upload unsupported");
  if (!allowed) return uiText("Format unsupported");
  return uiText(printer.capabilities.can_start ? "Upload + start" : "Upload only");
}

function lineOf(facts: (string | null)[]) {
  return facts.filter(Boolean).join(" · ");
}

/** The printers a file is sent to now, each with what keeps it from printing. */
export function SendDestinationField({
  printers,
  available,
  selected,
  retiredIds,
  rows,
  compatibility,
  removable,
  disabled,
  advice,
  onChange,
  onRemove,
}: {
  printers: readonly PrinterRead[];
  available: readonly PrinterRead[];
  selected: readonly PrinterRead[];
  retiredIds: readonly number[];
  rows: FleetRows | undefined;
  compatibility: CompatibilityRead | null;
  removable: boolean;
  disabled: boolean;
  advice: (printer: PrinterRead) => ReactNode;
  onChange: (ids: number[]) => void;
  onRemove: (id: number) => void;
}) {
  return (
    <div className="space-y-3">
      <OptionPicker
        multiple
        label={uiText("Destination")}
        placeholder={uiText("Choose printers")}
        searchPlaceholder={uiText("Search printers")}
        value={selected.map(({ id }) => id)}
        onChange={onChange}
        disabled={disabled}
        options={printers.map((printer) => {
          const allowed = available.some(({ id }) => id === printer.id);
          const verdict = compatibility?.printers.find(
            (row) => row.printer_id === printer.id,
          )?.verdict;
          return {
            value: printer.id,
            label: printer.name,
            description: lineOf([
              ...printerFacts(printer, rows),
              deliveryAbility(printer, allowed),
              verdict ? knownUiText(verdict) : null,
            ]),
            disabled: !allowed || retiredIds.includes(printer.id),
          };
        })}
      />
      {selected.length > 0 && (
        <ul className="space-y-2">
          {selected.map((printer) => (
            <li
              key={printer.id}
              className="flex min-w-0 items-center gap-3 rounded-md border border-border px-3 py-2"
            >
              <span
                aria-hidden
                className={`size-2 shrink-0 rounded-full ${printer.status === "ready" ? "bg-success" : "bg-muted-foreground"}`}
              />
              <div className="min-w-0 flex-1">
                <span className="block wrap-anywhere text-sm font-medium">{printer.name}</span>
                <span className="block text-xs text-muted-foreground">
                  {lineOf(printerFacts(printer, rows))}
                </span>
                {advice(printer)}
              </div>
              {removable ? (
                <Button
                  size="icon-sm"
                  variant="ghost"
                  disabled={disabled}
                  aria-label={uiText("Remove {value1}", { value1: printer.name })}
                  title={uiText("Remove")}
                  onClick={() => onRemove(printer.id)}
                >
                  <X className="size-4" aria-hidden />
                </Button>
              ) : (
                <Link
                  href={`/printers/${printer.id}`}
                  className="shrink-0 text-xs text-muted-foreground hover:underline"
                >
                  {uiText("Printer details")}
                </Link>
              )}
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs leading-relaxed text-muted-foreground">
        {uiText("Based on the last recorded printer state. Unknown values don't block sending.")}
      </p>
    </div>
  );
}
