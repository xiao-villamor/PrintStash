import {
  queryOptions,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";

import {
  searchProductCatalog,
  defineField,
  removeField,
  saveManufacturer,
  deleteManufacturer,
  importSpoolmanSnapshot,
  previewSpoolmanSnapshot,
  createSpool,
  getInventory,
  getSpoolHistory,
  updateSpool,
  weighSpool,
} from "@/lib/api/inventory";
import { queryKeys } from "@/lib/query-client";
import type {
  Inventory,
  FieldDefinition,
  Manufacturer,
  ManufacturerDetails,
  Spool,
  SpoolDetails,
  SpoolMovement,
  SpoolOpening,
  SpoolReading,
} from "@/types/inventory";

const inventoryRoot = ["inventory"] as const;
const stockKey = [...inventoryRoot, "stock"] as const;

const inventoryOptions = queryOptions({
  queryKey: stockKey,
  queryFn: ({ signal }) => getInventory({ signal }),
  staleTime: 0,
});

export function useInventory(enabled = true) {
  return useQuery({ ...inventoryOptions, enabled });
}

export function refreshInventory(client: QueryClient) {
  return Promise.all([
    client.invalidateQueries({ queryKey: inventoryRoot }),
    client.invalidateQueries({ queryKey: queryKeys.spools }),
    client.invalidateQueries({ queryKey: queryKeys.spoolmanStatus }),
  ]);
}

const historyKey = (id: number) => [...inventoryRoot, "history", id] as const;
const HISTORY_PAGE = 100;

export function useSpoolHistory(id: number) {
  return useInfiniteQuery<
    SpoolMovement[],
    Error,
    InfiniteData<SpoolMovement[]>,
    ReturnType<typeof historyKey>,
    number | null
  >({
    queryKey: historyKey(id),
    initialPageParam: null,
    queryFn: ({ pageParam, signal }) =>
      getSpoolHistory(id, { before: pageParam, limit: HISTORY_PAGE }, { signal }),
    getNextPageParam: (page) => (page.length < HISTORY_PAGE ? null : (page.at(-1)?.id ?? null)),
    staleTime: 0,
  });
}

export type SpoolWrite =
  | { kind: "create"; spool: SpoolOpening; operationId: string }
  | {
      kind: "edit";
      id: number;
      revision: number;
      details: SpoolDetails & { nfc_uid?: string | null };
    }
  | { kind: "archive"; id: number; revision: number; archived: boolean }
  | { kind: "weigh"; id: number; revision: number; reading: SpoolReading; operationId: string };

function send(write: SpoolWrite): Promise<Spool> {
  switch (write.kind) {
    case "create":
      return createSpool(write.spool, write.operationId);
    case "edit":
      return updateSpool(write.id, write.revision, write.details);
    case "archive":
      return updateSpool(write.id, write.revision, { archived: write.archived });
    case "weigh":
      return weighSpool(write.id, write.revision, write.reading, write.operationId);
  }
}

function withReceipt(inventory: Inventory, receipt: Spool): Inventory {
  const known = inventory.spools.find(({ id }) => id === receipt.id);
  if (known && known.revision > receipt.revision) return inventory;
  return {
    ...inventory,
    source: "local",
    spools: known
      ? inventory.spools.map((spool) => (spool.id === receipt.id ? receipt : spool))
      : [...inventory.spools, receipt],
  };
}

async function publish(client: QueryClient, receipt: Spool) {
  await client.cancelQueries({ queryKey: stockKey, exact: true });
  client.setQueryData<Inventory>(
    stockKey,
    (inventory) => inventory && withReceipt(inventory, receipt),
  );
}

export function useSpoolWrite() {
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: send,
    onSuccess: (receipt) => publish(client, receipt),
    onSettled: () => {
      void refreshInventory(client);
    },
  });
}

/** The spool as the server has it now, or null when it is gone. */
export function useLatestSpool() {
  const client = useQueryClient();
  return async (id: number): Promise<Spool | null> => {
    const { spools } = await client.fetchQuery(inventoryOptions);
    return spools.find((spool) => spool.id === id) ?? null;
  };
}

export function useCatalogProducts(query: string) {
  return useInfiniteQuery({
    queryKey: ["filament-catalog", query],
    initialPageParam: 0,
    queryFn: ({ signal, pageParam }) => searchProductCatalog(query, pageParam, { signal }),
    getNextPageParam: (page, _pages, offset) => {
      const next = offset + page.products.length;
      return next < page.total && next > offset ? next : undefined;
    },
    staleTime: Infinity,
  });
}

export function useSnapshotPreview() {
  return useMutation({ networkMode: "always", mutationFn: previewSpoolmanSnapshot });
}

export function useSnapshotImport() {
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: importSpoolmanSnapshot,
    onSettled: () => {
      void refreshInventory(client);
    },
  });
}

type ManufacturerWrite =
  | { kind: "save"; details: ManufacturerDetails; base: Manufacturer | null }
  | { kind: "delete"; base: Manufacturer };

export function useManufacturerWrite() {
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (write: ManufacturerWrite) => {
      if (write.kind === "save") await saveManufacturer(write.details, write.base);
      else await deleteManufacturer(write.base);
    },
    onSettled: () => refreshInventory(client),
  });
}

export function useTagLookup() {
  const client = useQueryClient();
  return async (uid: string) => {
    const { spools } = await client.fetchQuery(inventoryOptions);
    return spools.find((row) => row.nfc_uid === uid)?.label_ref;
  };
}

export function useFieldWrite() {
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (field: Omit<FieldDefinition, "id"> | Pick<FieldDefinition, "id">) => {
      if ("id" in field) await removeField(field.id);
      else await defineField(field);
    },
    onSettled: () => refreshInventory(client),
  });
}
