import { requestApi, getJson, sendJson, type GetJsonOptions } from "@/lib/api/request";
import type {
  CatalogPage,
  FieldDefinition,
  Manufacturer,
  ManufacturerDetails,
  Inventory,
  Spool,
  SpoolDetails,
  SpoolMovement,
  SpoolOpening,
  SpoolReading,
} from "@/types/inventory";

const inventoryPath = "/api/v1/inventory";
const spoolPath = (id: number) => `${inventoryPath}/spools/${id}`;

export function getInventory(options?: GetJsonOptions): Promise<Inventory> {
  return getJson<Inventory>(inventoryPath, options);
}

export function createSpool(spool: SpoolOpening, operationId: string): Promise<Spool> {
  return sendJson<Spool>(`${inventoryPath}/spools`, "POST", {
    ...spool,
    operation_id: operationId,
  });
}

export function updateSpool(
  id: number,
  revision: number,
  changes: SpoolDetails | { archived: boolean },
): Promise<Spool> {
  return sendJson<Spool>(spoolPath(id), "PATCH", { ...changes, revision });
}

export function weighSpool(
  id: number,
  revision: number,
  reading: SpoolReading,
  operationId: string,
): Promise<Spool> {
  return sendJson<Spool>(`${spoolPath(id)}/weigh`, "POST", {
    ...reading,
    revision,
    operation_id: operationId,
  });
}

/** Newest movement first. `before` continues below the last one already read. */
export function getSpoolHistory(
  id: number,
  page: { before: number | null; limit: number },
  options?: GetJsonOptions,
): Promise<SpoolMovement[]> {
  const search = new URLSearchParams({ limit: String(page.limit) });
  if (page.before !== null) search.set("before", String(page.before));
  return getJson<SpoolMovement[]>(`${spoolPath(id)}/history?${search}`, options);
}

export function searchProductCatalog(
  q: string,
  offset: number,
  options?: GetJsonOptions,
): Promise<CatalogPage> {
  const params = new URLSearchParams({ q, offset: String(offset) });
  return getJson<CatalogPage>(`${inventoryPath}/catalog?${params}`, options);
}

export function importSpoolmanSnapshot(
  rows: unknown[] | { snapshot?: unknown[]; preview: string },
): Promise<{ created: number; unchanged: number }> {
  return sendJson(
    Array.isArray(rows)
      ? `${inventoryPath}/import/spoolman`
      : rows.snapshot
        ? `${inventoryPath}/import/spoolman/switch`
        : `${inventoryPath}/import/spoolman/connected/switch`,
    "POST",
    rows,
  );
}

type ReferenceStatus = "matched" | "missing" | "archived" | "mismatch" | "unverified";

export function previewSpoolmanSnapshot(rows: unknown[] | null): Promise<{
  switch_token?: string;
  new: number;
  archived: number;
  tag_hints?: number;
  active_grams: number;
  unchanged: number;
  conflicts: number[];
  feeds?: {
    printer: string;
    slot: string;
    spool_id: number;
    status: ReferenceStatus;
  }[];
  prints?: {
    job_id: number;
    tool_index: number | null;
    spool_id: number;
    status: ReferenceStatus | "other_inventory";
  }[];
}> {
  return sendJson(
    rows === null
      ? `${inventoryPath}/import/spoolman/connected/preview`
      : `${inventoryPath}/import/spoolman/preview`,
    "POST",
    rows,
  );
}

const manufacturers = inventoryPath + "/manufacturers";

export function saveManufacturer(details: ManufacturerDetails, base: Manufacturer | null) {
  return base
    ? sendJson<Manufacturer>(manufacturers + "/" + base.id, "PUT", {
        ...details,
        revision: base.revision,
      })
    : sendJson<Manufacturer>(manufacturers, "POST", details);
}

export function deleteManufacturer(base: Manufacturer) {
  return requestApi<void>(manufacturers + "/" + base.id + "?revision=" + base.revision, {
    method: "DELETE",
  });
}

export function defineField(field: Omit<FieldDefinition, "id">) {
  return sendJson<FieldDefinition>(inventoryPath + "/fields", "POST", field);
}

export function removeField(id: string) {
  return requestApi<void>(inventoryPath + "/fields/" + id, { method: "DELETE" });
}
