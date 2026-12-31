"use client";
import { previewsInFlight, type ModelPreviews } from "@/types/previews";

import { useEffect, useEffectEvent, useMemo, useRef } from "react";

import { followModel, type EventNotice } from "@/lib/events";

/**
 * Most Models one grid follows for a thumbnail still to come. The server caps
 * subscriptions per socket, and a page of placeholders is a fresh upload, not a
 * whole library.
 */
export const MAX_FOLLOWED = 24;

/**
 * How long arrivals are gathered into one refresh. Following a page of
 * placeholders is acknowledged once per Model, and a bulk upload settles its
 * thumbnails together; one projection read should cover a whole burst.
 */
export const ARRIVAL_COALESCE_MS = 250;

type ThumbnailCard = { id: number; thumbnail_url: string | null; previews: ModelPreviews };

/** The live channels and the authorized projection must cover the same Models. */
export function waitingForThumbnails(models: readonly ThumbnailCard[]): Set<number> {
  const waiting = new Set<number>();
  for (const model of models) {
    if (model.thumbnail_url === null || previewsInFlight(model.previews)) waiting.add(model.id);
    if (waiting.size === MAX_FOLLOWED) break;
  }
  return waiting;
}

function isDerivativeArrival(notice: EventNotice): boolean {
  return (
    notice.type === "derivative" &&
    (notice.kind === "thumbnail" || notice.kind === "previews") &&
    ["ready", "skipped", "failed", "cancelled"].includes(notice.state)
  );
}

/**
 * Refresh a list when a thumbnail it is waiting for lands.
 *
 * A fresh upload's Model appears before its thumbnail is derived; the card
 * shows a placeholder. This follows the Models on screen that still have no
 * thumbnail (up to `MAX_FOLLOWED`) and calls `onArrival` when one of their
 * thumbnails settles, when the server confirms it is following one (a
 * thumbnail that settled before then was announced to nobody), or after a
 * reconnect, so the list refetches through its authorized query instead of
 * the user reloading.
 */
export function useThumbnailArrivals(
  models: readonly ThumbnailCard[],
  onArrival: (ids: readonly number[]) => void,
): void {
  const waiting = useMemo(() => waitingForThumbnails(models), [models]);
  const subscriptions = useRef(new Map<number, () => void>());
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  const arrivals = useRef(new Set<number>());
  const refresh = useEffectEvent(onArrival);

  useEffect(() => {
    const stops = subscriptions.current;
    const ids = arrivals.current;
    return () => {
      ids.clear();
      for (const stop of stops.values()) stop();
      stops.clear();
      if (pending.current !== null) clearTimeout(pending.current);
      pending.current = null;
    };
  }, []);

  useEffect(() => {
    const stops = subscriptions.current;
    // Give up slots before taking new ones. Rejoining a retained channel
    // would cause another acknowledgement and an unnecessary projection read.
    for (const [id, stop] of stops) {
      if (waiting.has(id)) continue;
      stop();
      stops.delete(id);
      arrivals.current.delete(id);
    }
    if (stops.size === 0 && pending.current !== null) {
      clearTimeout(pending.current);
      pending.current = null;
    }

    const receive = (id: number, notice: EventNotice) => {
      const ids = arrivals.current;
      if (notice.type === "subscribed" || notice.type === "resync") {
        // Any acknowledgement can catch up the followed window. Work on
        // another Model may already be ready before its own acknowledgement.
        if (ids.size < stops.size) {
          for (const followed of stops.keys()) ids.add(followed);
        }
      } else if (isDerivativeArrival(notice)) {
        ids.add(id);
      } else {
        return;
      }
      if (pending.current !== null) return;
      pending.current = setTimeout(() => {
        pending.current = null;
        const batch = [...ids];
        ids.clear();
        if (batch.length > 0) refresh(batch);
      }, ARRIVAL_COALESCE_MS);
    };
    for (const id of waiting) {
      if (!stops.has(id))
        stops.set(
          id,
          followModel(id, (notice) => receive(id, notice)),
        );
    }
  }, [waiting]);
}
