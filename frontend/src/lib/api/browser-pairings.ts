import { editHeaders, requireEditingReceipt } from "./editing";
import type { EditingBase } from "@/types/editing";
import { getJson, requestApi, jsonHeaders, type GetJsonOptions } from "@/lib/api/request";
import type { BrowserDevicePatch, BrowserDeviceRead, BrowserPairingCreateRead } from "@/types";

const PAIRINGS_PATH = "/api/v1/browser-pairings";

export function createBrowserPairing(
  options: { signal?: AbortSignal } = {},
): Promise<BrowserPairingCreateRead> {
  return requestApi<BrowserPairingCreateRead>(PAIRINGS_PATH, {
    method: "POST",
    headers: jsonHeaders(),
    body: "{}",
    signal: options.signal,
  });
}

export function listBrowserDevices(options: GetJsonOptions = {}): Promise<BrowserDeviceRead[]> {
  return getJson<BrowserDeviceRead[]>(PAIRINGS_PATH, { ...options });
}

export async function renameBrowserDevice(
  deviceId: number,
  body: BrowserDevicePatch,
  options: { base: EditingBase; signal?: AbortSignal },
): Promise<BrowserDeviceRead> {
  const saved = await requestApi<BrowserDeviceRead>(`${PAIRINGS_PATH}/${deviceId}`, {
    method: "PATCH",
    headers: { ...jsonHeaders(), ...editHeaders("browser-device", deviceId, options.base) },
    body: JSON.stringify(body),
    signal: options.signal,
  });
  requireEditingReceipt(saved, options.base);
  if (saved.id !== deviceId) throw new Error("browser_identity_mismatch");
  return saved;
}

export function revokeBrowserDevice(
  deviceId: number,
  options: { signal?: AbortSignal } = {},
): Promise<void> {
  return requestApi<void>(`${PAIRINGS_PATH}/${deviceId}`, {
    method: "DELETE",
    signal: options.signal,
  });
}
