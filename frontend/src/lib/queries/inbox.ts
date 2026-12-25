import { useEffect } from "react";
import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  batchPendingImports,
  capturePendingImport,
  countPendingImports,
  dismissPendingImport,
  getPendingImport,
  importPendingImport,
  listPendingImports,
  retryPendingImport,
  updatePendingImport,
} from "@/lib/api/inbox";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { InboxItem } from "@/types";

export const inboxApi = {
  batchPendingImports,
  capturePendingImport,
  dismissPendingImport,
  getPendingImport,
  importPendingImport,
  listPendingImports,
  retryPendingImport,
  updatePendingImport,
};
export type InboxApi = typeof inboxApi;
export const inboxKeys = {
  all: ["inbox"] as const,
  snapshots: ["inbox", "snapshot"] as const,
  history: ["inbox", "snapshot", "history"] as const,
  count: ["inbox", "snapshot", "count"] as const,
  detail: (id: number | null) => ["inbox", "detail", id] as const,
};
const ACTIVE_STATES = new Set<InboxItem["state"]>(["captured", "resolving", "importing"]);
export function inboxIsActive(item: InboxItem) {
  return ACTIVE_STATES.has(item.state);
}
export function inboxIsTerminal(item: InboxItem) {
  return item.state === "completed" || item.state === "failed" || item.state === "dismissed";
}

function publishHistoryCount(client: QueryClient, rows: InboxItem[]) {
  if (!client.getQueryState(inboxKeys.count)) return;
  if (!client.getQueryCache().find({ queryKey: inboxKeys.history })?.isActive()) return;
  void client.cancelQueries({ queryKey: inboxKeys.count });
  client.setQueryData(
    inboxKeys.count,
    rows.filter((item) => item.state !== "completed" && item.state !== "dismissed").length,
  );
}

function publishSnapshotRow(client: QueryClient, item: InboxItem, includeNew = false) {
  client.setQueryData<InboxItem[]>(inboxKeys.history, (rows) => {
    if (!rows) return;
    if (item.state === "dismissed") return rows.filter((row) => row.id !== item.id);
    if (includeNew && !rows.some((row) => row.id === item.id)) return [item, ...rows];
    return rows.map((row) => (row.id === item.id ? item : row));
  });
}

function refreshCount(client: QueryClient) {
  void client.cancelQueries({ queryKey: inboxKeys.count });
  void client.invalidateQueries({ queryKey: inboxKeys.count });
}

/** Complete queue/history projection; navigation excludes completed history. */
export function useInboxSnapshot(api: Pick<InboxApi, "listPendingImports"> = inboxApi) {
  const client = useQueryClient();
  return useQuery({
    queryKey: inboxKeys.history,
    queryFn: async ({ signal }) => {
      const countAtStart = client.getQueryState(inboxKeys.count);
      const rows = await api.listPendingImports(true, signal);
      if (!signal.aborted && client.getQueryState(inboxKeys.count) === countAtStart)
        publishHistoryCount(client, rows);
      return rows;
    },
    refetchInterval: (query) => (query.state.data?.some(inboxIsActive) ? 1_500 : false),
  });
}

export function useInboxCount(enabled: boolean) {
  return useQuery({
    queryKey: inboxKeys.count,
    queryFn: ({ signal }) => countPendingImports(signal),
    enabled,
    refetchOnReconnect: "always",
    refetchInterval: 30_000,
  });
}

export function useInboxItem(
  id: number | null,
  api: Pick<InboxApi, "getPendingImport">,
  forcePolling: boolean,
) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: inboxKeys.detail(id),
    queryFn: ({ signal }) => {
      if (id === null) throw new Error("Inbox id is required");
      return api.getPendingImport(id, signal);
    },
    enabled: id !== null,
    refetchInterval: (query) =>
      query.state.data &&
      !inboxIsTerminal(query.state.data) &&
      (forcePolling || inboxIsActive(query.state.data))
        ? 1_500
        : false,
  });
  // A detail response refreshes the row represented in the shared list. This is
  // cache reconciliation, never a second copy held in component state.
  useEffect(() => {
    if (!query.data || client.getQueryData(inboxKeys.detail(query.data.id)) !== query.data) return;
    const item = query.data;
    publishSnapshotRow(client, item);
    if (item.state === "completed" || item.state === "dismissed") refreshCount(client);
  }, [client, query.data]);
  return query;
}

/** Inbox commands declare the snapshot/detail views they affect. */
export function useInboxCommands(api: InboxApi = inboxApi) {
  const client = useQueryClient();
  const cancel = () => client.cancelQueries({ queryKey: inboxKeys.all });
  const prepare = async ({ session }: { session: number }) => {
    const version = session;
    requireSessionVersion(version);
    await cancel();
    requireSessionVersion(version);
    return version;
  };
  const refresh = (session: number | undefined) => {
    if (getSessionVersion() === session) refreshCount(client);
  };
  const assertSession = (version: number | undefined) => {
    if (version === undefined) throw new Error("Inbox mutation session context is required");
    requireSessionVersion(version);
  };
  const publish = async (item: InboxItem, version: number | undefined, includeNew = false) => {
    assertSession(version);
    await cancel();
    assertSession(version);
    client.setQueryData(inboxKeys.detail(item.id), item);
    assertSession(version);
    publishSnapshotRow(client, item, includeNew);
  };
  const remove = (ids: number[], version: number | undefined) => {
    assertSession(version);
    client.setQueryData<InboxItem[]>(inboxKeys.history, (items) => {
      assertSession(version);
      return items?.filter((item) => !ids.includes(item.id));
    });
    for (const id of ids) {
      assertSession(version);
      client.removeQueries({ queryKey: inboxKeys.detail(id) });
    }
  };
  return {
    capture: useMutation({
      mutationFn: ({ url, session }: { url: string; session: number }) => {
        requireSessionVersion(session);
        return api.capturePendingImport({ url });
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: async (item, _, version) => {
        await publish(item, version, true);
        assertSession(version);
        void client.invalidateQueries({ queryKey: inboxKeys.history });
      },
    }),
    dismiss: useMutation({
      mutationFn: ({ id, session }: { id: number; session: number }) => {
        requireSessionVersion(session);
        return api.dismissPendingImport(id);
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: async (_, { id }, version) => {
        assertSession(version);
        await cancel();
        remove([id], version);
      },
    }),
    batch: useMutation({
      mutationFn: ({
        payload,
        session,
      }: {
        payload: Parameters<InboxApi["batchPendingImports"]>[0];
        session: number;
      }) => {
        requireSessionVersion(session);
        return api.batchPendingImports(payload);
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: async (items, { payload }, version) => {
        assertSession(version);
        await cancel();
        assertSession(version);
        if (payload.action === "dismiss") remove(payload.item_ids, version);
        else for (const item of items) await publish(item, version);
      },
    }),
    retry: useMutation({
      mutationFn: ({ id, session }: { id: number; session: number }) => {
        requireSessionVersion(session);
        return api.retryPendingImport(id);
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: async (item, _, version) => {
        await publish(item, version);
        assertSession(version);
        void client.invalidateQueries({ queryKey: inboxKeys.detail(item.id) });
      },
    }),
    update: useMutation({
      mutationFn: ({
        id,
        payload,
        session,
      }: {
        id: number;
        payload: Parameters<typeof updatePendingImport>[1];
        session: number;
      }) => {
        requireSessionVersion(session);
        return api.updatePendingImport(id, payload);
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: (item, _, version) => publish(item, version),
    }),
    import: useMutation({
      mutationFn: ({
        id,
        selectedIds,
        session,
      }: {
        id: number;
        selectedIds: string[];
        session: number;
      }) => {
        requireSessionVersion(session);
        return api.importPendingImport(id, selectedIds);
      },
      onMutate: prepare,
      onSettled: (_, _error, _variables, version) => refresh(version),
      onSuccess: (item, _, version) => publish(item, version),
    }),
  };
}
