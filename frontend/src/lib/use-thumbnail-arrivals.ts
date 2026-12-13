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

function isArrival(notice: EventNotice): boolean {
  if (notice.type === "resync" || notice.type === "subscribed") return true;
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
  onArrival: () => void,
): void {
  const waiting = useMemo(() => waitingForThumbnails(models), [models]);
  const subscriptions = useRef(new Map<number, () => void>());
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  const refresh = useEffectEvent(onArrival);

  useEffect(() => {
    const stops = subscriptions.current;
    return () => {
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
    }
    if (stops.size === 0 && pending.current !== null) {
      clearTimeout(pending.current);
      pending.current = null;
    }

    const receive = (notice: EventNotice) => {
      if (pending.current !== null || !isArrival(notice)) return;
      pending.current = setTimeout(() => {
        pending.current = null;
        refresh();
      }, ARRIVAL_COALESCE_MS);
    };
    for (const id of waiting) {
      if (!stops.has(id)) stops.set(id, followModel(id, receive));
    }
  }, [waiting]);
}
