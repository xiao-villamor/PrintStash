import type { MonitorCredentials } from "@/components/printer-connection-fields";
import type { OctoPrintKey } from "@/features/printers/octoprint-key";
import { setupProviderFields, type PrinterSetupKind } from "@/lib/printer-providers";
import type { PrinterCreate } from "@/types";
import type { PrusaLinkAuthMode } from "@/types/printers";

export interface PrinterSecrets {
  moonrakerKey: string;
  bambuSerial: string;
  bambuAccessCode: string;
  prusaAuthMode: PrusaLinkAuthMode;
  prusaUsername: string;
  prusaSecret: string;
  octoprintApiKey: string;
  centauriAccessCode: string;
  centauriMainboardId: string;
}

export const NO_PRINTER_SECRETS: PrinterSecrets = {
  moonrakerKey: "",
  bambuSerial: "",
  bambuAccessCode: "",
  prusaAuthMode: "digest",
  prusaUsername: "maker",
  prusaSecret: "",
  octoprintApiKey: "",
  centauriAccessCode: "",
  centauriMainboardId: "",
};

export function printerConnection(
  setupKind: PrinterSetupKind,
  address: string,
  credentials: MonitorCredentials,
  secrets: PrinterSecrets,
  octoprint: OctoPrintKey,
): Partial<PrinterCreate> {
  const { provider } = setupProviderFields(setupKind);
  const payload: Partial<PrinterCreate> = {};
  if (provider === "moonraker") {
    payload.moonraker_url = address;
    payload.api_key = secrets.moonrakerKey || undefined;
  } else if (provider === "creality_lan") {
    payload.creality_url = address;
  } else if (provider === "ultimaker") {
    payload.ultimaker_url = address;
  } else if (provider === "raise3d") {
    payload.raise3d_url = address;
    payload.raise3d_password = credentials.raise3d_password;
  } else if (provider === "duet") {
    payload.duet_url = address;
    if (credentials.duet_password) payload.duet_password = credentials.duet_password;
  } else if (provider === "bambu_lan") {
    payload.bambu_host = address;
    payload.bambu_serial = secrets.bambuSerial.trim();
    payload.bambu_access_code = secrets.bambuAccessCode;
  } else if (provider === "flashforge") {
    payload.flashforge_url = address;
    payload.flashforge_serial = credentials.flashforge_serial?.trim();
    payload.flashforge_check_code = credentials.flashforge_check_code?.trim();
  } else if (provider === "prusalink") {
    payload.prusalink_url = address;
    payload.prusalink_auth_mode = secrets.prusaAuthMode;
    if (secrets.prusaAuthMode === "digest") {
      payload.prusalink_username = secrets.prusaUsername.trim();
      payload.prusalink_password = secrets.prusaSecret;
    } else {
      payload.prusalink_api_key = secrets.prusaSecret;
    }
  } else if (provider === "elegoo_centauri") {
    payload.elegoo_centauri_host = address;
    if (setupKind === "elegoo_centauri_carbon_2") {
      payload.elegoo_centauri_access_code = secrets.centauriAccessCode;
    } else {
      payload.elegoo_centauri_mainboard_id = secrets.centauriMainboardId.trim() || undefined;
    }
  } else if (provider === "octoprint") {
    payload.octoprint_url = address;
    if (octoprint.request.phase === "allowed") {
      payload.octoprint_key_request = octoprint.request.id;
    } else {
      payload.octoprint_api_key = secrets.octoprintApiKey;
    }
  }
  return payload;
}
