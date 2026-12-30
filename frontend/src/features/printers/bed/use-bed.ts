import { onlineManager, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import { clearBed, getBed, type Bed, type ClearedPrint } from "@/lib/api/bed-labels";
import { ApiError } from "@/lib/errors";
import { bedView } from "./view";

export type BedRead =
  | { status: "loading" }
  | { status: "gone" | "signedOut" | "denied" | "limited" }
  | { status: "unreachable"; retry: () => void }
  | { status: "ready"; bed: Bed };

const REFRESH_MS = 5_000;

const bedKey = (token: string) => ["bed", token] as const;

const REFUSALS = { 401: "signedOut", 403: "denied", 404: "gone" } as const;

function refusal(error: Error | null) {
  if (!(error instanceof ApiError)) return null;
  const { status } = error;
  return status === 401 || status === 403 || status === 404 ? REFUSALS[status] : null;
}

/** The bed a label opens, read again while the screen is open: another phone may answer first. */
export function useBed(token: string): BedRead {
  const online = useSyncExternalStore(
    (changed) => onlineManager.subscribe(changed),
    () => onlineManager.isOnline(),
  );
  const read = useQuery({
    queryKey: bedKey(token),
    queryFn: ({ signal }) => getBed(token, signal),
    refetchInterval: (query) => (refusal(query.state.error) ? false : REFRESH_MS),
    staleTime: 0,
    retry: false,
  });
  const refused = refusal(read.error);
  if (refused) return { status: refused };
  if (online && read.error instanceof ApiError && read.error.status === 429)
    return { status: "limited" };
  if (!online || read.isError) return { status: "unreachable", retry: () => void read.refetch() };
  return read.data ? { status: "ready", bed: read.data } : { status: "loading" };
}

/** Who cleared the bed: this phone, or somebody before it. */
export type Confirmation = "confirmed" | "answered";

/**
 * Confirms the prints the person was shown, never one that ended since. A phone without
 * a connection fails at once, so no confirmation waits to be sent later.
 */
export function useBedConfirmation(token: string, read: BedRead) {
  const client = useQueryClient();
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const command = useMutation({
    networkMode: "always",
    mutationFn: async (prints: readonly ClearedPrint[]): Promise<Confirmation> =>
      (await clearBed(token, prints)).confirmed ? "confirmed" : "answered",
    onMutate: () => setConfirmation(null),
    onSuccess: setConfirmation,
    onSettled: () => client.invalidateQueries({ queryKey: bedKey(token) }),
  });
  const waitsAgain =
    read.status === "ready" && bedView(read.bed).kind === "waiting" && !command.isPending;
  if (waitsAgain && confirmation === "confirmed") setConfirmation(null);
  return {
    confirmation,
    pending: command.isPending,
    error: command.error,
    confirm: (prints: readonly ClearedPrint[]) => command.mutate(prints),
  };
}
