import type { PrinterProvider, PrinterRead } from "@/types";
import type { PrinterVariant } from "@/types/printers";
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
  "RatRig V-Core 4",
  "RatRig V-Core 4 Hybrid",
  "RatRig V-Core 4 IDEX",
  "RatRig V-Minion",
  "Sovol SV06",
  "Sovol SV06 Plus",
  "Sovol SV06 ACE",
  "Sovol SV06 Plus ACE",
  "Sovol SV07",
  "Sovol SV08",
  "Sovol SV08 MAX",
  "Sovol Zero",
  "Snapmaker U1",
  "Anycubic Vyper",
  "Anycubic Kobra 2",
  "Anycubic Kobra 2 Pro",
  "Anycubic Kobra 3",
  "Anycubic Kobra 3 V2",
  "Anycubic Kobra 3 Max",
  "Anycubic Kobra S1",
  "Anycubic Kobra S1 Max",
  "Flashforge Adventurer 5M",
  "Flashforge Adventurer 5M Pro",
  "Flashforge Creator 5",
  "Flashforge Creator 5 Pro",
  "Flashforge AD5X",
  "UltiMaker S5",
  "Qidi Q1 Pro",
  "Qidi Q2",
  "Qidi X-Plus 3",
  "Qidi X-Plus 4",
  "Qidi X-Plus 5",
  "Qidi X-Max 3",
  "Qidi X-Max 4",
];

/** `generic` is how older printers stored a setup without a variant. */
export function printerVariant({ provider_variant }: Pick<PrinterRead, "provider_variant">) {
  return provider_variant === "generic" ? null : (provider_variant ?? null);
}

/**
 * The setups an added printer can change between. Moonraker's differ only in the names they
 * read. The two Elegoo Centauri ones speak different protocols, so neither can replace the other.
 */
export function interchangeableSetups(
  provider: PrinterProvider,
): Array<{ variant: PrinterVariant | null; label: string }> {
  if (provider !== "moonraker") return [];
  return SHARED_PRINTER_CONTRACT.setupOptions
    .filter((option) => option.provider === provider)
    .map(({ variant, label }) => ({ variant, label: knownUiText(label) }));
}

export function providerLabel(printer: Pick<PrinterRead, "provider" | "provider_variant">): string {
  if (printer.provider === "moonraker" && printer.provider_variant === "elegoo_neptune4")
    return "Elegoo Neptune 4 / Moonraker";
  const variant = printerVariant(printer);
  if (printer.provider === "moonraker" && !variant) return "Moonraker";
  const option = SHARED_PRINTER_CONTRACT.setupOptions.find(
    (entry) => entry.provider === printer.provider && entry.variant === variant,
  );
  if (option) return knownUiText(option.label);
  if (printer.provider === "elegoo_centauri") return "Elegoo Centauri";
  throw new Error(`Unknown printer setup: ${printer.provider} / ${variant}`);
}

export function providerAddress(
  printer: Pick<
    PrinterRead,
    | "provider"
    | "moonraker_url"
    | "bambu_host"
    | "prusalink_url"
    | "elegoo_centauri_host"
    | "octoprint_url"
    | "creality_url"
    | "duet_url"
    | "flashforge_url"
    | "ultimaker_url"
    | "raise3d_url"
  >,
): string {
  if (printer.provider === "creality_lan") return printer.creality_url ?? "";
  if (printer.provider === "duet") return printer.duet_url ?? "";
  if (printer.provider === "ultimaker") return printer.ultimaker_url ?? "";
  if (printer.provider === "raise3d") return printer.raise3d_url ?? "";
  if (printer.provider === "flashforge") return printer.flashforge_url ?? "";
  if (printer.provider === "prusalink") return printer.prusalink_url || "PrusaLink";
  if (printer.provider === "octoprint") return printer.octoprint_url || "OctoPrint";
  if (printer.provider === "bambu_lan") return printer.bambu_host || "Bambu LAN";
  if (printer.provider === "elegoo_centauri") {
    return printer.elegoo_centauri_host || "Elegoo Centauri";
  }
  return printer.moonraker_url;
}

export function providerSerial(printer: PrinterRead) {
  return printer.provider === "flashforge" ? printer.flashforge_serial : printer.bambu_serial;
}

export function providerCredential(printer: PrinterRead) {
  switch (printer.provider) {
    case "creality_lan":
    case "ultimaker":
      return null;
    case "raise3d":
      return { label: uiText("Raise3D password"), configured: printer.has_raise3d_password };
    case "duet":
      return { label: uiText("Duet password"), configured: printer.has_duet_password };
    case "flashforge":
      return { label: uiText("Check code"), configured: printer.has_flashforge_check_code };
    case "bambu_lan":
      return { label: uiText("LAN access code"), configured: printer.has_bambu_access_code };
    case "prusalink":
      return printer.prusalink_auth_mode === "api_key"
        ? { label: uiText("API key"), configured: printer.has_prusalink_api_key }
        : { label: uiText("Password"), configured: printer.has_prusalink_password };
    case "elegoo_centauri":
      return {
        label: uiText("Printer access code"),
        configured: printer.has_elegoo_centauri_access_code,
      };
    case "octoprint":
      return { label: uiText("API key"), configured: printer.has_octoprint_api_key };
    case "moonraker":
      return { label: uiText("Moonraker API key"), configured: printer.has_api_key };
  }
}

/** PrintStash only watches these printers until a superuser allows it to send. */
export function needsDispatchGrant(provider: PrinterProvider) {
  const { capabilities } = SHARED_PRINTER_CONTRACT.providers[provider];
  return !capabilities.some((capability) => capability === "start");
}

export function isMonitoringOnly({ capabilities }: PrinterRead) {
  return (
    capabilities.can_live_status &&
    !capabilities.can_upload &&
    !capabilities.can_start &&
    !capabilities.can_pause &&
    !capabilities.can_resume &&
    !capabilities.can_cancel &&
    !capabilities.can_send_gcode
  );
}

export function canSchedulePrinter({ capabilities }: PrinterRead) {
  return capabilities.can_upload && capabilities.can_start;
}

export function isDispatchDestination(printer: PrinterRead) {
  return printer.access.can_print && canSchedulePrinter(printer);
}

export const MONITOR_PASSWORD_PATTERN = String.raw`(?=.*\S)(?:[^\p{C}\p{Z}]| ){1,255}`;

export function asksForBedRelease(provider: PrinterProvider) {
  const waitsOnceTheQueueIsGranted = monitoringUrlField(provider, "") !== undefined;
  return !waitsOnceTheQueueIsGranted;
}

export function monitoringUrlField(provider: PrinterProvider, value: string) {
  const url = value.trim();
  const httpOrigin = /^https?:\/\/[^\s/?#@\\%]*[^\s/?#@\\%:]\/?$/i;
  function field(id: string, label: string, placeholder: string, pattern: RegExp) {
    const valid =
      url.length <= 512 && pattern.test(url) && URL.canParse(url) && new URL(url).port !== "0";
    return {
      id,
      label,
      placeholder,
      problem:
        !value || valid ? "" : uiText("Enter an address like {value1}", { value1: placeholder }),
    };
  }
  switch (provider) {
    case "creality_lan":
      return field(
        "creality-url",
        uiText("Creality URL"),
        "ws://192.168.1.50:9999",
        /^ws:\/\/[^\s/?#@\\]+:\d+\/?$/i,
      );
    case "ultimaker":
      return field("ultimaker-url", uiText("UltiMaker URL"), "http://192.168.1.50", httpOrigin);
    case "raise3d":
      return field("raise3d-url", uiText("Raise3D URL"), "http://192.168.1.50:10800", httpOrigin);
    case "duet":
      return field("duet-url", uiText("Duet URL"), "http://192.168.1.50", httpOrigin);
    case "flashforge":
      return field(
        "flashforge-url",
        uiText("Flashforge URL"),
        "http://192.168.1.50:8898",
        httpOrigin,
      );
    case "moonraker":
    case "bambu_lan":
    case "prusalink":
    case "elegoo_centauri":
    case "octoprint":
      return undefined;
  }
}

export function setupProviderFields(kind: PrinterSetupKind) {
  const option = SHARED_PRINTER_CONTRACT.setupOptions.find(({ value }) => value === kind);
  if (!option) throw new Error(`Unknown printer setup kind: ${kind}`);
  return option.variant
    ? { provider: option.provider, provider_variant: option.variant }
    : { provider: option.provider };
}
