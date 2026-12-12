import type { PrinterCreate, PrinterRead } from "@/types";
import { SHARED_PRINTER_CONTRACT } from "@/generated/printer-contracts";
import { knownUiText, uiText } from "./locale";

export type PrinterSetupKind = (typeof SHARED_PRINTER_CONTRACT.setupOptions)[number]["value"];

// The shared contract's PrusaLink blurb mentions Prusa Connect; PrintStash only
// speaks to the local PrusaLink API, so the frontend states that explicitly.
function setupDescription(kind: PrinterSetupKind, contractDescription: string): string {
  if (kind === "prusalink") return "Local Prusa FDM connection; Prusa Connect cloud is not used.";
  return contractDescription;
}

export const PRINTER_SETUP_OPTIONS: Array<{
  value: PrinterSetupKind;
  label: string;
  description: string;
}> = SHARED_PRINTER_CONTRACT.setupOptions.map(({ value, label, description }) => ({
  value,
  get label() {
    return knownUiText(label);
  },
  get description() {
    return knownUiText(setupDescription(value, description));
  },
}));

// Curated so the model picker on the printer card is a select, not free text
// (avoids typos). Not exhaustive — "Other" in the picker covers anything
// missing here with a one-off custom label.
export const PRINTER_MODEL_OPTIONS: string[] = [
  "Bambu Lab A1 mini",
  "Bambu Lab A1",
  "Bambu Lab P1P",
  "Bambu Lab P1S",
  "Bambu Lab X1",
  "Bambu Lab X1 Carbon",
  "Bambu Lab X1E",
  "Bambu Lab H2D",
  "Bambu Lab H2S",
  "Prusa MINI+",
  "Prusa MK3S+",
  "Prusa MK4",
  "Prusa MK4S",
  "Prusa CORE One",
  "Prusa XL",
  "Elegoo Neptune 3",
  "Elegoo Neptune 3 Pro",
  "Elegoo Neptune 3 Plus",
  "Elegoo Neptune 3 Max",
  "Elegoo Neptune 4",
  "Elegoo Neptune 4 Pro",
  "Elegoo Neptune 4 Plus",
  "Elegoo Neptune 4 Max",
  "Elegoo Centauri Carbon",
  "Elegoo Centauri Carbon 2",
  "Creality Ender 3",
  "Creality Ender 3 Pro",
  "Creality Ender 3 V2",
  "Creality Ender 3 V2 Neo",
  "Creality Ender 3 V3",
  "Creality Ender 3 V3 SE",
  "Creality Ender 3 V3 KE",
  "Creality Ender 3 V3 Plus",
  "Creality Ender 3 V4",
  "Creality Ender 3 S1",
  "Creality Ender 3 S1 Pro",
  "Creality Ender 3 S1 Plus",
  "Creality Ender 5",
  "Creality Ender 5 Pro",
  "Creality Ender 5 Plus",
  "Creality Ender 5 S1",
  "Creality Ender 5 Max",
  "Creality Ender 6",
  "Creality Hi",
  "Creality K1",
  "Creality K1 Max",
  "Creality K1C",
  "Creality K1 SE",
  "Creality K2",
  "Creality K2 Plus",
  "Creality K2 Pro",
  "Creality K2 SE",
  "Creality CR-10",
  "Creality CR-10 V2",
  "Creality CR-10 V3",
  "Creality CR-10 SE",
  "Creality CR-10 Max",
  "Creality CR-6 SE",
  "Creality CR-6 Max",
  "Creality CR-M4",
  "Creality Sermoon V1",
  "Voron 0",
  "Voron 2.4",
  "Voron Trident",
  "Voron Switchwire",
  "RatRig V-Core 3",
  "Sovol SV06",
  "Sovol SV06 Plus",
  "Sovol SV07",
  "Sovol SV08",
  "Anycubic Vyper",
  "Anycubic Kobra 2",
  "Anycubic Kobra 3",
  "Anycubic Kobra 3 Max",
  "Anycubic Kobra S1",
  "Flashforge Adventurer 5M",
  "Flashforge Adventurer 5M Pro",
  "Qidi Q1 Pro",
  "Qidi X-Plus 3",
  "Qidi X-Max 3",
];

export function providerLabel(printer: Pick<PrinterRead, "provider" | "provider_variant">): string {
  if (printer.provider === "prusalink") return "PrusaLink";
  if (printer.provider === "octoprint") return "OctoPrint";
  if (printer.provider === "bambu_lan") return "Bambu LAN";
  if (printer.provider_variant === "elegoo_centauri_carbon_2") return "Elegoo Centauri Carbon 2";
  if (printer.provider_variant === "elegoo_centauri_carbon") return "Elegoo Centauri Carbon";
  if (printer.provider_variant === "elegoo_neptune4") return "Elegoo Neptune 4 / Moonraker";
  return "Moonraker";
}

/** Remote control requires a distinct, explicit start on the uploaded file. */
export function canQueueTo(printer: PrinterRead): boolean {
  return !printer.connect_site && printer.access.can_print;
}

export function labPermission(upload: boolean, start: boolean): string {
  return uiText(start ? "Upload + start" : upload ? "Upload only" : "connect.monitor");
}

export function providerAddress(
  printer: Pick<
    PrinterRead,
    | "provider"
    | "connect_site"
    | "moonraker_url"
    | "bambu_host"
    | "prusalink_url"
    | "elegoo_centauri_host"
    | "octoprint_url"
  >,
): string {
  if (printer.connect_site) return printer.connect_site;
  if (printer.provider === "prusalink") return printer.prusalink_url || "PrusaLink";
  if (printer.provider === "octoprint") return printer.octoprint_url || "OctoPrint";
  if (printer.provider === "bambu_lan") return printer.bambu_host || "Bambu LAN";
  if (printer.provider === "elegoo_centauri") {
    return printer.elegoo_centauri_host || "Elegoo Centauri";
  }
  return printer.moonraker_url;
}

export function setupProviderFields(
  kind: PrinterSetupKind,
): Pick<PrinterCreate, "provider" | "provider_variant"> {
  const option = SHARED_PRINTER_CONTRACT.setupOptions.find(({ value }) => value === kind);
  if (!option) throw new Error(`Unknown printer setup kind: ${kind}`);
  return option.variant
    ? { provider: option.provider, provider_variant: option.variant }
    : { provider: option.provider };
}
