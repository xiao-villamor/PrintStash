import { QueryCache, type Query } from "@tanstack/react-query";
import { isConnectionFailure } from "@/lib/errors";
import { whenServerReturns } from "@/lib/events";

export const RECOVERY_LIMIT = 3;

type CachedQuery = Pick<Query<unknown, unknown, unknown>, "isActive" | "state">;

export interface ReadRecovery {
  cache: QueryCache;
  forget: () => void;
}

export function createReadRecovery(): ReadRecovery {
  const attempts = new WeakMap<CachedQuery, number>();
  let stopWaiting: (() => void) | null = null;

  const attemptsOf = (query: CachedQuery) => attempts.get(query) ?? 0;
  const isLost = (query: CachedQuery) =>
    query.isActive() &&
    isConnectionFailure(query.state.error) &&
    attemptsOf(query) < RECOVERY_LIMIT;

  function forget() {
    stopWaiting?.();
    stopWaiting = null;
  }

  function readAgain() {
    stopWaiting = null;
    for (const query of cache.getAll().filter(isLost)) {
      attempts.set(query, attemptsOf(query) + 1);
      const sameRead = { meta: query.state.fetchMeta ?? undefined };
      query.fetch(undefined, sameRead).catch(() => undefined);
    }
  }

  const cache = new QueryCache({
    onSuccess: (_data, query) => {
      attempts.delete(query);
    },
    onError: (_error, query) => {
      if (isLost(query)) stopWaiting ??= whenServerReturns(readAgain);
    },
  });
  return { cache, forget };
}
