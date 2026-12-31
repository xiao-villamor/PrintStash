import { useState, useSyncExternalStore } from "react";
import { queryOptions, useQuery, type QueryClient } from "@tanstack/react-query";
import { getCardRevisions } from "@/lib/api/library-browse";
import { onAuthChange } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { useViewportAdmission } from "@/lib/use-viewport-admission";
import type { CardRevision } from "@/types/library-browse";

const CARD_BATCH_MAX = 100;
const CARD_BATCH_MS = 50;

interface Batch {
  cards: { id: number; signal: AbortSignal }[];
  revisions: Promise<ReadonlyMap<number, CardRevision>>;
}
let gathering: Batch | null = null;

function gather(): Batch {
  const cards: Batch["cards"] = [];
  const revisions = new Promise((resolve) => setTimeout(resolve, CARD_BATCH_MS)).then(() => {
    if (gathering?.cards === cards) gathering = null;
    return readBatch(cards.filter((card) => !card.signal.aborted));
  });
  return { cards, revisions };
}

async function readBatch(cards: Batch["cards"]): Promise<ReadonlyMap<number, CardRevision>> {
  if (cards.length === 0) return new Map();
  const controller = new AbortController();
  const abandon = () => {
    if (cards.every((card) => card.signal.aborted)) controller.abort();
  };
  for (const card of cards) card.signal.addEventListener("abort", abandon, { once: true });
  const ids = [...new Set(cards.map((card) => card.id))];
  const { items } = await getCardRevisions(ids, { signal: controller.signal });
  return new Map(items.map((item) => [item.model_id, item]));
}

async function readCardRevision(id: number, signal: AbortSignal): Promise<CardRevision | null> {
  const batch = (gathering ??= gather());
  batch.cards.push({ id, signal });
  if (batch.cards.length === CARD_BATCH_MAX) gathering = null;
  return (await batch.revisions).get(id) ?? null;
}

function cardRevisionOptions(id: number) {
  return queryOptions({
    queryKey: queryKeys.cardRevision(id),
    queryFn: ({ signal }) => readCardRevision(id, signal),
    staleTime: 30_000,
    retry: (failures, error) =>
      failures < 1 && !(error instanceof ApiError && error.status >= 400 && error.status < 500),
  });
}

/** Read a card's revision once it is in view and the first Model row's previews settled. */
export function useCardRevision(id: number) {
  const { ref, admitted } = useViewportAdmission();
  const startup = useLibraryStartup();
  const [session] = useState(getSessionVersion);
  const currentSession = useSyncExternalStore(onAuthChange, getSessionVersion);
  const active = session === currentSession;
  const query = useQuery({
    ...cardRevisionOptions(id),
    enabled: admitted && active && startup.canLoad("card-details"),
  });
  return { ref, revision: active ? query.data : undefined };
}

/** Read again, in one batch, the revisions of the cards on screen. */
export function refreshCardRevisions(client: QueryClient): Promise<void> {
  const [, , kind] = queryKeys.cardRevision(0);
  return client.invalidateQueries({
    queryKey: queryKeys.models,
    predicate: (query) => query.queryKey[2] === kind,
  });
}
