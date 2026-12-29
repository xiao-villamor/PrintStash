import type { DiscoveredPrinter } from "@/lib/api/printer-discovery";
import {
  PRINTER_MODEL_OPTIONS,
  providerLabel,
  setupProviderFields,
  PRINTER_SETUP_OPTIONS,
  type PrinterSetupKind,
} from "@/lib/printer-providers";

/** The integration in the "Add printer" form that connects a found printer. */
export function setupKindOf({ provider, variant }: DiscoveredPrinter): PrinterSetupKind {
  const match = PRINTER_SETUP_OPTIONS.find(({ value }) => {
    const fields = setupProviderFields(value);
    return fields.provider === provider && (fields.provider_variant ?? null) === variant;
  });
  if (!match) throw new Error(`No setup for a found ${provider} printer (${variant})`);
  return match.value;
}

/** The listed model a printer names itself after, with or without its brand. */
export function listedModel(model: string | null): string {
  if (model === null) return "";
  const said = model.toLowerCase();
  return (
    PRINTER_MODEL_OPTIONS.find((option) => {
      const listed = option.toLowerCase();
      return listed === said || listed.endsWith(` ${said}`);
    }) ?? ""
  );
}

function integrationLabel(printer: DiscoveredPrinter): string {
  return providerLabel({ provider: printer.provider, provider_variant: printer.variant });
}

export function candidateName(printer: DiscoveredPrinter): string {
  return printer.name ?? printer.model ?? integrationLabel(printer);
}

export function candidateDetail(printer: DiscoveredPrinter): string {
  const place = printer.address.replace(/^[a-z]+:\/\//, "");
  return `${printer.model ?? integrationLabel(printer)} · ${place}`;
}
