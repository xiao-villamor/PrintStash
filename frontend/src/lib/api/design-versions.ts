import { getJson, requestApi, sendJson, type GetJsonOptions } from "@/lib/api/request";
import type {
  DesignVersionPage,
  DesignVersionPreflightRead,
  DesignVersionRead,
  DesignVersionUpdate,
} from "@/types";

const base = (modelId: number) => `/api/v1/models/${modelId}/design-versions`;

/** Newest first; `before` continues with older version numbers. */
export function listDesignVersions(
  modelId: number,
  { limit, before, signal }: { limit?: number; before?: number } & GetJsonOptions = {},
): Promise<DesignVersionPage> {
  const query = new URLSearchParams();
  if (limit !== undefined) query.set("limit", String(limit));
  if (before !== undefined) query.set("before", String(before));
  const suffix = query.size ? `?${query}` : "";
  return getJson<DesignVersionPage>(`${base(modelId)}${suffix}`, { signal });
}

/** Refused with `design_version_active_changed` when another activation won. */
export function activateDesignVersion(
  modelId: number,
  versionId: number,
  expectedActiveVersionId: number,
): Promise<DesignVersionPage> {
  return sendJson<DesignVersionPage>(`${base(modelId)}/${versionId}/activate`, "POST", {
    expected_active_version_id: expectedActiveVersionId,
  });
}

export function updateDesignVersion(
  modelId: number,
  versionId: number,
  update: DesignVersionUpdate,
): Promise<DesignVersionRead> {
  return sendJson<DesignVersionRead>(`${base(modelId)}/${versionId}`, "PATCH", update);
}

/**
 * Takes back a version nothing depends on and releases its geometry. Refused
 * for the active version and for one with later versions, Revisions, prints
 * or a share link.
 */
export function removeDesignVersion(
  modelId: number,
  versionId: number,
  confirmStorageRisk = false,
): Promise<void> {
  const query = confirmStorageRisk ? "?confirm_storage_risk=true" : "";
  return requestApi<void>(`${base(modelId)}/${versionId}${query}`, { method: "DELETE" });
}

export function preflightDesignVersion(
  modelId: number,
  sha256: string,
  parentVersionIds: number[],
): Promise<DesignVersionPreflightRead> {
  return sendJson<DesignVersionPreflightRead>(`${base(modelId)}/preflight`, "POST", {
    sha256,
    parent_version_ids: parentVersionIds,
  });
}
