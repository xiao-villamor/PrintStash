import type { EditingBase } from "@/types/editing";
import type { UnavailableSliceEngine } from "@/types/slicing";
import { isNextEditingVersion, requireEditingBase, requireEditingReceipt } from "./editing";
import { getJson, jsonHeaders, requestApi } from "./request";

const root = "/api/v1/slicing/settings";

export interface EngineSettings extends EditingBase {
  engines: (UnavailableSliceEngine & { enabled: boolean })[];
}

export function readEngineSettings(signal: AbortSignal) {
  return getJson<EngineSettings>(root, { signal });
}

export async function switchEngine(
  id: string,
  enabled: boolean,
  base: EditingBase,
  signal: AbortSignal,
) {
  requireEditingBase(base);
  const saved = await requestApi<EngineSettings>(`${root}/${encodeURIComponent(id)}`, {
    method: "PUT",
    headers: {
      ...jsonHeaders(),
      "If-Match": `"slicing-settings-e${base.edit_epoch}-v${base.edit_version}"`,
      "X-PrintStash-Edit-Contract": "conditional-v1",
    },
    body: JSON.stringify({ enabled }),
    signal,
  });
  requireEditingReceipt(saved, base);
  if (
    !isNextEditingVersion(saved, base) ||
    saved.engines.find((row) => row.id === id)?.enabled !== enabled
  )
    throw new Error("Unconfirmed slicing engine setting");
  return saved;
}
