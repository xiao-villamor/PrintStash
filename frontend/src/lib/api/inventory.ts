import { getJson, sendJson, type GetJsonOptions } from "@/lib/api/request";
import type {
  CatalogPage,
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
  rows: unknown[],
): Promise<{ created: number; unchanged: number }> {
  return sendJson(`${inventoryPath}/import/spoolman`, "POST", rows);
}

export function previewSpoolmanSnapshot(
  rows: unknown[],
): Promise<{
  new: number;
  archived: number;
  active_grams: number;
  unchanged: number;
  conflicts: number[];
}> {
  return sendJson(`${inventoryPath}/import/spoolman/preview`, "POST", rows);
}
