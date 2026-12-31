import { editHeaders, requireEditingBase, requireEditingReceipt } from "@/lib/api/editing";
import type { EditingBase } from "@/types/editing";
import {
  authHeaders,
  getJson,
  sendJson,
  requestApi,
  jsonHeaders,
  type GetJsonOptions,
} from "@/lib/api/request";
import { SpoolmanStatus, SpoolmanTestResult, SpoolmanUpdate, SpoolRead } from "@/types";
import type {
  SpoolmanConsumptionFilter,
  SpoolmanConsumptionPage,
  SpoolmanConsumptionReceipt,
  SpoolmanConsumptionResolution,
  SpoolmanOwnership,
} from "@/types/spoolman";

const consumptionPath = "/api/v1/spoolman/consumption-receipts";

function spoolmanSettingsHeaders(base: EditingBase) {
  requireEditingBase(base);
  return {
    "If-Match": `"spoolman-settings-e${base.edit_epoch}-v${base.edit_version}"`,
    "X-PrintStash-Edit-Contract": "conditional-v1",
  };
}

export function getSpoolmanStatus(options: GetJsonOptions = {}): Promise<SpoolmanStatus> {
  return getJson<SpoolmanStatus>("/api/v1/spoolman", options);
}

export async function updateSpoolman(
  body: SpoolmanUpdate,
  options: { base: EditingBase; signal?: AbortSignal },
): Promise<SpoolmanStatus> {
  const row = await requestApi<SpoolmanStatus>("/api/v1/spoolman", {
    method: "PUT",
    body: JSON.stringify(body),
    signal: options.signal,
    headers: {
      ...jsonHeaders(),
      ...spoolmanSettingsHeaders(options.base),
    },
  });
  requireEditingReceipt(row, options.base);
  return row;
}

export function testSpoolman(
  override?: {
    base_url?: string;
    api_key?: string;
  },
  options: GetJsonOptions = {},
): Promise<SpoolmanTestResult> {
  return requestApi<SpoolmanTestResult>("/api/v1/spoolman/test", {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(override ?? {}),
    signal: options.signal,
  });
}

export function listSpools(
  includeArchived = false,
  options: GetJsonOptions & { base?: EditingBase } = {},
): Promise<SpoolRead[]> {
  const q = includeArchived ? "?include_archived=true" : "";
  return requestApi<SpoolRead[]>(`/api/v1/spoolman/spools${q}`, {
    signal: options.signal,
    cache: "no-store",
    headers: options.base && { ...authHeaders(), ...spoolmanSettingsHeaders(options.base) },
  });
}

export interface SpoolmanSyncResult {
  created: number;
  updated: number;
  adopted: number;
  unlinked: number;
}

export function syncSpoolmanFilaments(): Promise<SpoolmanSyncResult> {
  return sendJson<SpoolmanSyncResult>("/api/v1/spoolman/sync-filaments", "POST", {});
}

export function inspectSpoolmanOwnership(
  printerId: number,
  options: GetJsonOptions = {},
): Promise<SpoolmanOwnership> {
  return getJson<SpoolmanOwnership>(`/api/v1/spoolman/printers/${printerId}/ownership`, options);
}

export function listSpoolmanConsumption(
  filter: SpoolmanConsumptionFilter,
  cursor: string | null,
  options: GetJsonOptions = {},
): Promise<SpoolmanConsumptionPage> {
  const search = new URLSearchParams({ status: filter });
  if (cursor !== null) search.set("cursor", cursor);
  return getJson<SpoolmanConsumptionPage>(`${consumptionPath}?${search}`, options);
}

export async function getSpoolmanConsumptionReceipt(
  id: number,
  options: GetJsonOptions = {},
): Promise<SpoolmanConsumptionReceipt> {
  const receipt = await getJson<SpoolmanConsumptionReceipt>(`${consumptionPath}/${id}`, options);
  requireEditingBase(receipt);
  if (receipt.id !== id) throw new Error("Unexpected Spoolman consumption receipt");
  return receipt;
}

export async function reconcileSpoolmanConsumption(
  id: number,
  resolution: SpoolmanConsumptionResolution,
  { base, signal }: { base: EditingBase; signal?: AbortSignal },
): Promise<SpoolmanConsumptionReceipt> {
  const receipt = await requestApi<SpoolmanConsumptionReceipt>(
    `${consumptionPath}/${id}/reconcile`,
    {
      method: "POST",
      headers: { ...jsonHeaders(), ...editHeaders("spoolman-consumption", id, base) },
      body: JSON.stringify({ resolution }),
      signal,
    },
  );
  requireEditingReceipt(receipt, base);
  if (receipt.id !== id || receipt.state !== "reconciled" || receipt.resolution !== resolution)
    throw new Error("Unexpected Spoolman consumption acknowledgement");
  return receipt;
}

/** Say which spool was in a tray nobody chose. PrintStash then deducts its part. */
export async function chooseSpoolmanReceiptSpool(
  id: number,
  spool: { id: number; selection_target: string },
  { base, signal }: { base: EditingBase; signal?: AbortSignal },
): Promise<SpoolmanConsumptionReceipt> {
  const receipt = await requestApi<SpoolmanConsumptionReceipt>(`${consumptionPath}/${id}/spool`, {
    method: "POST",
    headers: { ...jsonHeaders(), ...editHeaders("spoolman-consumption", id, base) },
    body: JSON.stringify({ spool_id: spool.id, spool_selection_target: spool.selection_target }),
    signal,
  });
  requireEditingReceipt(receipt, base);
  if (receipt.id !== id || receipt.spool_id !== spool.id)
    throw new Error("Unexpected Spoolman consumption acknowledgement");
  return receipt;
}
