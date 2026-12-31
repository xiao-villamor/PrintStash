import { useCallback, useRef, useSyncExternalStore } from "react";
import { skipToken, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { refreshFleet } from "@/features/printers/queries";
import * as api from "@/lib/api/spool-reservations";
import { useAuth } from "@/lib/auth-context";
import { getUser, onAuthChange } from "@/lib/auth-store";
import { parseApiInstant } from "@/lib/format";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type {
  ReservationAccountingInput,
  ReservationGrams,
  ReservationObservation,
  ReservationPreviewInput,
  ReservationQueueDecision,
  ReservationQueueFilter,
} from "@/types/spool-reservations";

const reservations = (session: number | null) => ["spoolman", "reservations", session] as const;
export const reservationKeys = {
  session: reservations,
  preview: (session: number | null, input: ReservationPreviewInput | null) =>
    [...reservations(session), "preview", input] as const,
  queue: (session: number | null, filter: ReservationQueueFilter) =>
    [...reservations(session), "queue", filter] as const,
};

function observationDeadline(observation: ReservationObservation | undefined) {
  return observation?.state === "fresh"
    ? parseApiInstant(observation.fresh_until)?.valueOf()
    : undefined;
}

function deadlineReached(deadline: number | undefined) {
  return deadline !== undefined && deadline <= Date.now();
}

export function reservationObservationHasExpired(observation: ReservationObservation | undefined) {
  return deadlineReached(observationDeadline(observation));
}

/** Expiry is a presentation change. The user decides when to read stock again. */
export function useReservationObservationExpiry(observation: ReservationObservation | undefined) {
  const deadline = observationDeadline(observation);
  const subscribe = useCallback(
    (notify: () => void) => {
      if (deadline === undefined || deadlineReached(deadline)) return () => {};
      let timeout: number;
      const schedule = () => {
        timeout = window.setTimeout(
          () => {
            if (deadlineReached(deadline)) notify();
            else schedule();
          },
          Math.min(deadline - Date.now(), 2_147_483_647),
        );
      };
      schedule();
      document.addEventListener("visibilitychange", notify);
      return () => {
        window.clearTimeout(timeout);
        document.removeEventListener("visibilitychange", notify);
      };
    },
    [deadline],
  );
  return useSyncExternalStore(
    subscribe,
    () => deadlineReached(deadline),
    () => false,
  );
}

function useReservationSession() {
  const { user, verified } = useAuth();
  const version = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const stored = getUser();
  return verified && user?.is_superuser && stored?.is_superuser && user.id === stored.id
    ? version
    : null;
}

export function useReservationPreview(input: ReservationPreviewInput | null) {
  const session = useReservationSession();
  const draft =
    session !== null &&
    input?.spool_selection_target &&
    (input.spool_id != null || input.spool_plan?.length)
      ? input
      : null;
  return useQuery({
    queryKey: reservationKeys.preview(session, draft),
    queryFn:
      session !== null && draft
        ? ({ signal }) => {
            requireSessionVersion(session);
            return api.previewReservation(draft, { signal });
          }
        : skipToken,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
}

export function useReservationQueue(filter: ReservationQueueFilter, enabled = true) {
  const session = useReservationSession();
  const activeSession = enabled ? session : null;
  return useQuery({
    queryKey: reservationKeys.queue(activeSession, filter),
    queryFn:
      activeSession !== null
        ? ({ signal }) => {
            requireSessionVersion(activeSession);
            return api.getReservationQueue(filter, { signal });
          }
        : skipToken,
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}

export async function refreshReservations(
  client: QueryClient,
  session: number,
  closingPreview?: {
    input: ReservationPreviewInput;
    refetch: ReturnType<typeof useReservationPreview>["refetch"];
  },
) {
  if (session !== getSessionVersion()) return;
  const queryKey = reservations(session);
  const closingQuery =
    closingPreview &&
    client.getQueryCache().find({
      queryKey: reservationKeys.preview(session, closingPreview.input),
      exact: true,
    });
  // A read already in flight can precede the command even when it has no
  // cached data. Retire that request before asking for the new projection.
  await client.cancelQueries({ queryKey });
  if (session !== getSessionVersion()) return;
  if (!closingPreview || !closingQuery) {
    void client.invalidateQueries({ queryKey });
    return;
  }

  // Keep the submitted snapshot stale for the next opening. Its observer
  // can still be mounted while React commits the close, and peers can share its key.
  void client.invalidateQueries({ queryKey, refetchType: "none" });
  void client.refetchQueries(
    {
      queryKey,
      type: "active",
      predicate: (query) =>
        query !== closingQuery ||
        query.observers.some((observer) => {
          const { isEnabled, refetch } = observer.getCurrentResult();
          return isEnabled && refetch !== closingPreview.refetch;
        }),
    },
    { cancelRefetch: false },
  );
}

export function useReservationCommands() {
  const client = useQueryClient();
  const session = useReservationSession();
  const active = useRef(false);

  async function run<T>(write: () => Promise<T>) {
    if (session === null || !getUser()?.is_superuser)
      throw new DOMException("Reservation administrator required", "AbortError");
    requireSessionVersion(session);
    if (active.current) throw new Error("Reservation command already pending");
    active.current = true;
    try {
      const result = await write();
      requireSessionVersion(session);
      refreshFleet(client, session);
      await refreshReservations(client, session);
      requireSessionVersion(session);
      return result;
    } finally {
      active.current = false;
    }
  }

  return {
    saveMargin: (marginG: ReservationGrams | number, etag: string) =>
      run(() => api.updateReservationMargin(marginG, { etag })),
    decideJob: (jobId: number, decision: ReservationQueueDecision, etag: string) =>
      run(() => api.decideReservationJob(jobId, decision, { etag })),
    accountAttempt: (attemptId: number, input: ReservationAccountingInput, etag: string) =>
      run(() => api.resolveReservationAccounting(attemptId, input, { etag })),
  };
}
