import { printerVariant, providerAddress, providerSerial } from "@/lib/printer-providers";
import type { PrinterRead, PrinterUpdate } from "@/types";
import type { PrinterVariant } from "@/types/printers";

/** What the operator has typed. The secret starts empty: the stored one is never read back. */
export interface PrinterSettingsDraft {
  name: string;
  modelName: string;
  group: string;
  notes: string;
  costProfile: number | null;
  variant: PrinterVariant | null;
  address: string;
  serial: string;
  username: string;
  mainboardId: string;
  secret: string | null;
  providerMaterialSync: boolean;
  operatorReleaseRequired: boolean;
}

export function printerSettingsDraft(printer: PrinterRead): PrinterSettingsDraft {
  return {
    name: printer.name,
    modelName: printer.model_name ?? "",
    group: printer.group ?? "",
    notes: printer.notes ?? "",
    costProfile: printer.cost_profile_id ?? null,
    variant: printerVariant(printer),
    address: providerAddress(printer),
    serial: providerSerial(printer) ?? "",
    username: printer.prusalink_username ?? "",
    mainboardId: printer.elegoo_centauri_mainboard_id ?? "",
    secret: "",
    providerMaterialSync: printer.provider_material_sync_enabled,
    operatorReleaseRequired: printer.operator_release_required,
  };
}

/** Which sections hold an edit that has not been saved. */
export function unsavedPrinterSettings(printer: PrinterRead, draft: PrinterSettingsDraft) {
  const stored = printerSettingsDraft(printer);
  return {
    identity:
      draft.name.trim() !== stored.name ||
      draft.modelName !== stored.modelName ||
      draft.group !== stored.group,
    costing: draft.costProfile !== stored.costProfile,
    connection:
      draft.variant !== stored.variant ||
      draft.address !== stored.address ||
      draft.serial !== stored.serial ||
      draft.username !== stored.username ||
      draft.mainboardId !== stored.mainboardId ||
      draft.secret !== "" ||
      draft.providerMaterialSync !== stored.providerMaterialSync,
    scheduling: draft.operatorReleaseRequired !== stored.operatorReleaseRequired,
    notes: draft.notes !== stored.notes,
  };
}

export type UnsavedPrinterSettings = ReturnType<typeof unsavedPrinterSettings>;
/** Cards after the form that save each change at once, so they hold no unsaved edit. */
export type PrinterSettingsCompanionId = "dispatchGrant" | "cameras" | "failureAlerts";
export type PrinterSettingsSectionId =
  | keyof UnsavedPrinterSettings
  | PrinterSettingsCompanionId
  | "slicer";

function connectionUpdate(
  printer: PrinterRead,
  { variant, address, serial, username, mainboardId, secret }: PrinterSettingsDraft,
): PrinterUpdate {
  const stored = printerSettingsDraft(printer);
  const update: PrinterUpdate = {};
  const moved = address !== stored.address;
  switch (printer.provider) {
    case "moonraker":
      if (variant !== stored.variant) update.provider_variant = variant;
      if (moved) update.moonraker_url = address;
      if (secret) update.api_key = secret;
      break;
    case "bambu_lan":
      if (moved) update.bambu_host = address;
      if (serial !== stored.serial) update.bambu_serial = serial;
      if (secret) update.bambu_access_code = secret;
      break;
    case "creality_lan":
      if (address.trim() !== stored.address) update.creality_url = address.trim();
      break;
    case "ultimaker":
      if (address.trim() !== stored.address) update.ultimaker_url = address.trim();
      break;
    case "raise3d":
      if (address.trim() !== stored.address) update.raise3d_url = address.trim();
      if (secret) update.raise3d_password = secret;
      break;
    case "duet":
      if (address.trim() !== stored.address) update.duet_url = address.trim();
      if (secret !== "") update.duet_password = secret;
      break;
    case "flashforge":
      if (address.trim() !== stored.address) update.flashforge_url = address.trim();
      if (serial.trim() !== stored.serial) update.flashforge_serial = serial.trim();
      if (secret) update.flashforge_check_code = secret.trim();
      break;
    case "prusalink":
      if (moved) update.prusalink_url = address;
      if (username !== stored.username) update.prusalink_username = username;
      if (secret && printer.prusalink_auth_mode === "api_key") update.prusalink_api_key = secret;
      else if (secret) update.prusalink_password = secret;
      break;
    case "elegoo_centauri":
      if (moved) update.elegoo_centauri_host = address;
      if (mainboardId !== stored.mainboardId) update.elegoo_centauri_mainboard_id = mainboardId;
      if (secret) update.elegoo_centauri_access_code = secret;
      break;
    case "octoprint":
      if (moved) update.octoprint_url = address;
      if (secret) update.octoprint_api_key = secret;
      break;
  }
  return update;
}

/** Only what the operator changed, so an untouched field cannot overwrite a newer value. */
export function printerSettingsUpdate(
  printer: PrinterRead,
  draft: PrinterSettingsDraft,
): PrinterUpdate {
  const stored = printerSettingsDraft(printer);
  const update: PrinterUpdate = {};
  if (draft.name.trim() !== stored.name) update.name = draft.name.trim();
  if (draft.modelName !== stored.modelName) update.model_name = draft.modelName;
  if (draft.group !== stored.group) update.group = draft.group;
  if (draft.notes !== stored.notes) update.notes = draft.notes;
  if (draft.costProfile !== stored.costProfile) update.cost_profile_id = draft.costProfile;
  if (draft.providerMaterialSync !== stored.providerMaterialSync)
    update.provider_material_sync_enabled = draft.providerMaterialSync;
  if (draft.operatorReleaseRequired !== stored.operatorReleaseRequired)
    update.operator_release_required = draft.operatorReleaseRequired;
  return { ...update, ...connectionUpdate(printer, draft) };
}
