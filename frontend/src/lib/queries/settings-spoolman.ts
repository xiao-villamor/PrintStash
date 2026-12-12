/** Spoolman settings own conditional writes and masked receipts; secrets remain local. */
import { useEffect, useRef, useSyncExternalStore } from "react";
import {
  queryOptions,
  useInfiniteQuery,
  useQueryClient,
  type InfiniteData,
} from "@tanstack/react-query";
import * as api from "@/lib/api/spoolman";
import { queryKeys } from "@/lib/query-client";
import { useAuth } from "@/lib/auth-context";
import { getUser, onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { parseApiError } from "@/lib/errors";
import { captureEditingBase } from "@/lib/api/editing";
import type { EditingBase } from "@/types/editing";
import type { SpoolmanStatus, SpoolmanUpdate } from "@/types";
import type {
  SpoolmanConsumptionFilter,
  SpoolmanConsumptionPage,
  SpoolmanConsumptionReceipt,
  SpoolmanConsumptionResolution,
} from "@/types/spoolman";

export function spoolmanStatusOptions(read = api.getSpoolmanStatus) {
  return queryOptions({
    queryKey: queryKeys.spoolmanStatus,
    queryFn: ({ signal }) => read({ signal }),
    retry: false,
  });
}

export function useSpoolmanAdministrator(): number | null {
  const { user } = useAuth();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const currentUser = getUser();
  return user?.is_superuser && currentUser?.is_superuser && currentUser.id === user.id
    ? session
    : null;
}

const consumptionLists = (session: number) => ["spoolman", "consumption", session, "list"] as const;
const consumptionList = (session: number, filter: SpoolmanConsumptionFilter) =>
  [...consumptionLists(session), filter] as const;

export function useSpoolmanConsumption(session: number, filter: SpoolmanConsumptionFilter) {
  return useInfiniteQuery<
    SpoolmanConsumptionPage,
    Error,
    InfiniteData<SpoolmanConsumptionPage>,
    ReturnType<typeof consumptionList>,
    string | null
  >({
    queryKey: consumptionList(session, filter),
    initialPageParam: null,
    queryFn: ({ pageParam, signal }) => api.listSpoolmanConsumption(filter, pageParam, { signal }),
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

export function spoolmanConsumptionReceiptOptions(session: number, id: number) {
  return queryOptions({
    queryKey: ["spoolman", "consumption", session, "receipt", id],
    queryFn: ({ signal }) => api.getSpoolmanConsumptionReceipt(id, { signal }),
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}

export function useSpoolmanReceiptResolution(session: number) {
  const client = useQueryClient();
  const active = useRef<AbortController | null>(null);
  useEffect(() => {
    const unsubscribe = onAuthChange(() => active.current?.abort());
    return () => {
      active.current?.abort();
      unsubscribe();
    };
  }, []);

  async function publish(receipt: SpoolmanConsumptionReceipt) {
    const key = consumptionLists(session);
    await client.cancelQueries({ queryKey: key });
    requireSessionVersion(session);
    for (const filter of ["needs_review", "all"] as const) {
      client.setQueryData<InfiniteData<SpoolmanConsumptionPage>>(
        consumptionList(session, filter),
        (previous) =>
          previous && {
            ...previous,
            pages: previous.pages.map((page) => ({
              ...page,
              items: page.items.flatMap((item) =>
                item.id !== receipt.id ||
                item.edit_epoch !== receipt.edit_epoch ||
                item.edit_version > receipt.edit_version
                  ? [item]
                  : filter === "all"
                    ? [receipt]
                    : [],
              ),
            })),
          },
      );
    }
    void client.invalidateQueries({ queryKey: key });
  }

  async function resolve(
    receipt: SpoolmanConsumptionReceipt,
    resolution: SpoolmanConsumptionResolution,
  ) {
    requireSessionVersion(session);
    if (active.current) throw new Error("Spoolman receipt command already pending");
    const controller = new AbortController();
    active.current = controller;
    try {
      const base = captureEditingBase(receipt);
      const saved = await api.reconcileSpoolmanConsumption(receipt.id, resolution, {
        base,
        signal: controller.signal,
      });
      controller.signal.throwIfAborted();
      await publish(saved);
      controller.signal.throwIfAborted();
      return saved;
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return { resolve, publish };
}

export function useSpoolmanCommands(canEdit: boolean) {
  const client = useQueryClient();
  const live = useRef(true);
  const active = useRef<AbortController | null>(null);
  useEffect(() => {
    live.current = true;
    if (!canEdit) active.current?.abort();
    const unsubscribe = onAuthChange(() => active.current?.abort());
    return () => {
      live.current = false;
      active.current?.abort();
      unsubscribe();
    };
  }, [canEdit]);
  async function run<T>(
    session: number,
    operation: (signal: AbortSignal, current: () => void) => Promise<T>,
  ): Promise<T> {
    requireSessionVersion(session);
    if (!live.current || !canEdit) throw new DOMException("Spoolman editor retired", "AbortError");
    if (active.current) throw new Error("Spoolman command already pending");
    const controller = new AbortController();
    active.current = controller;
    const current = () => {
      requireSessionVersion(session);
      controller.signal.throwIfAborted();
    };
    try {
      const result = await operation(controller.signal, current);
      current();
      return result;
    } catch (error) {
      current();
      if ([401, 403].includes(parseApiError(error).status))
        await client.invalidateQueries({ queryKey: queryKeys.spoolmanStatus, exact: true });
      throw error;
    } finally {
      if (active.current === controller) active.current = null;
    }
  }
  return {
    save: (body: SpoolmanUpdate, base: EditingBase, session: number) =>
      run(session, async (signal, current) => {
        const captured = captureEditingBase(base);
        await client.cancelQueries({ queryKey: queryKeys.spoolmanStatus, exact: true });
        current();
        const row = await api.updateSpoolman(body, { base: captured, signal });
        current();
        await client.cancelQueries({ queryKey: queryKeys.spoolmanStatus, exact: true });
        current();
        client.setQueryData<SpoolmanStatus>(queryKeys.spoolmanStatus, (previous) =>
          previous &&
          previous.edit_epoch === row.edit_epoch &&
          previous.edit_version <= row.edit_version
            ? row
            : previous,
        );
        void client.invalidateQueries({ queryKey: queryKeys.spools });
        return row;
      }),
    adopt: (session: number) =>
      run(session, async (_signal, current) => {
        await client.cancelQueries({ queryKey: queryKeys.spoolmanStatus, exact: true });
        current();
        const snapshot = await client.fetchQuery({ ...spoolmanStatusOptions(), staleTime: 0 });
        current();
        return snapshot;
      }),
    review: (session: number) => run(session, async (signal) => api.getSpoolmanStatus({ signal })),
    test: (body: Parameters<typeof api.testSpoolman>[0], session: number) =>
      run(session, async (signal) => api.testSpoolman(body, { signal })),
  };
}
