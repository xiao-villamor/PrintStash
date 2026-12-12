import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { listCostLots, readCostLot } from "@/lib/api/cost-lots";
import {
  listShipmentHistory,
  listShipments,
  readLotAvailability,
  readShipment,
} from "@/lib/api/shipments";
import { ApiError } from "@/lib/errors";

export interface ShipmentAccess {
  key: readonly ["shipments", string];
  onDenied: () => void;
}

export const ShipmentAccessContext = createContext<ShipmentAccess | null>(null);

export function useShipmentAccess() {
  const access = useContext(ShipmentAccessContext);
  if (!access) throw new Error("Missing shipment access");
  return access;
}

export function isDenied(error: ApiError) {
  return error.status === 401 || error.status === 403;
}

async function authorized<T>(access: ShipmentAccess, signal: AbortSignal, read: Promise<T>) {
  try {
    return await read;
  } catch (error) {
    if (!signal.aborted && error instanceof ApiError && isDenied(error)) access.onDenied();
    throw error;
  }
}

const policy = { gcTime: 0, staleTime: 0, retry: false };

export function useShipmentPage() {
  const access = useShipmentAccess();
  return useInfiniteQuery({
    ...policy,
    queryKey: [...access.key, "list"],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      authorized(access, signal, listShipments(pageParam, signal)),
    getNextPageParam: (last) => last.next_cursor,
  });
}

export function useShipment(id: number) {
  const access = useShipmentAccess();
  return useQuery({
    ...policy,
    queryKey: [...access.key, "detail", id],
    queryFn: ({ signal }) => authorized(access, signal, readShipment(id, signal)),
  });
}

export function useShipmentHistory(id: number) {
  const access = useShipmentAccess();
  return useInfiniteQuery({
    ...policy,
    queryKey: [...access.key, "history", id],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      authorized(access, signal, listShipmentHistory(id, pageParam, signal)),
    getNextPageParam: (last) => last.next_cursor,
  });
}

export function useClosedLots() {
  const access = useShipmentAccess();
  return useInfiniteQuery({
    ...policy,
    queryKey: [...access.key, "lots"],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => authorized(access, signal, listCostLots(pageParam, signal)),
    getNextPageParam: (last) => last.next_cursor,
  });
}

export function useLotName(id: number, enabled: boolean) {
  const access = useShipmentAccess();
  return useQuery({
    ...policy,
    enabled,
    queryKey: [...access.key, "lot", id],
    queryFn: ({ signal }) => authorized(access, signal, readCostLot(id, signal)),
  });
}

export function useLotAvailability(id: number) {
  const access = useShipmentAccess();
  return useQuery({
    ...policy,
    queryKey: [...access.key, "availability", id],
    queryFn: ({ signal }) => authorized(access, signal, readLotAvailability(id, signal)),
  });
}
