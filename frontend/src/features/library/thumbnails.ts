import { isModelPreviews, previewArtifact, type ModelPreviews } from "@/types/previews";
import { useEffect, useEffectEvent, useMemo, useState, useSyncExternalStore } from "react";
import {
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { getLibraryThumbnails } from "@/lib/api/library-browse";
import { ApiError } from "@/lib/errors";
import { onAuthChange, retirePrivateSessionScope } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { MAX_FOLLOWED, waitingForThumbnails } from "@/lib/use-thumbnail-arrivals";
import type { LibraryBrowsePage, LibraryThumbnailProjection } from "@/types/library-browse";
import { libraryBrowseKeys } from "./browse";

function decodeProjection(wire: LibraryThumbnailProjection): LibraryThumbnailProjection {
  // oxlint-disable anti-slop/no-runtime-typeof -- Foreign HTTP JSON must establish its authority token and nullable URL fields before it can retire private scope or publish assets.
  if (
    typeof wire?.authorization_revision !== "string" ||
    !wire.authorization_revision.length ||
    !Array.isArray(wire.items) ||
    !wire.items.every(
      (item) =>
        Number.isSafeInteger(item?.model_id) &&
        item.model_id > 0 &&
        (item.thumbnail_url === null || typeof item.thumbnail_url === "string") &&
        isBoundingBox(item.bounding_box) &&
        isModelPreviews(item.previews),
    )
  )
    throw new Error("invalid_thumbnail_projection");
  // oxlint-enable anti-slop/no-runtime-typeof
  return wire;
}

function isBoundingBox(value: LibraryThumbnailProjection["items"][number]["bounding_box"]) {
  return (
    value === null ||
    [value?.x_mm, value?.y_mm, value?.z_mm].every(
      (extent) => Number.isFinite(extent) && extent >= 0,
    )
  );
}

interface Arrivals {
  authorization: string;
  ids: number[];
}

interface ProjectionRead {
  batch: Arrivals;
  status: "pending" | "settled" | "failed";
}

type DeferredArrivals = readonly number[] | "window";

interface Reads {
  current: ProjectionRead | null;
  queued: DeferredArrivals;
}

function queueArrivals(queued: DeferredArrivals, arrived: readonly number[]): DeferredArrivals {
  if (queued === "window") return queued;
  const ids = new Set([...queued, ...arrived]);
  // Across filters, a clipped ID can still be visible when the read drains.
  return ids.size > MAX_FOLLOWED ? "window" : [...ids];
}

type ProjectionResult = UseQueryResult<LibraryThumbnailProjection>;

function retiresAccess(result: ProjectionResult, authorization: string | undefined) {
  if (result.isSuccess) return result.data.authorization_revision !== authorization;
  const error = result.error;
  return (
    error instanceof ApiError &&
    (error.status === 401 ||
      error.status === 403 ||
      (error.status === 409 && error.code === "browse_refresh_required"))
  );
}

function applyThumbnails(client: QueryClient, projection: LibraryThumbnailProjection) {
  if (!projection.items.length) return;
  const thumbnails = new Map(projection.items.map((item) => [item.model_id, item]));
  client.setQueriesData<InfiniteData<LibraryBrowsePage>>(
    { queryKey: libraryBrowseKeys.all },
    (data) => {
      if (!data) return data;
      let changed = false;
      const pages = data.pages.map((page) => {
        if (page.authorization_revision !== projection.authorization_revision) return page;
        const items = page.items.map((item) => {
          if (item.kind !== "model") return item;
          const projected = thumbnails.get(item.model.id);
          if (!projected) return item;
          const displayedPreviews = item.model.previews;
          // The projection has no freshness token for the selected Artifact's
          // views. A browse page may already contain a newer ready generation.
          const hasReadyPreviews =
            displayedPreviews.kind === "artifact" && displayedPreviews.state === "ready";
          const previews =
            !hasReadyPreviews &&
            previewArtifact(projected.previews) === previewArtifact(displayedPreviews)
              ? projected.previews
              : displayedPreviews;
          const thumbnail_url = item.model.thumbnail_url ?? projected.thumbnail_url;
          // Measurements do not advance browse_revision, so a card measured
          // after its page learns its extent here.
          const bounding_box = item.model.bounding_box ?? projected.bounding_box;
          if (
            thumbnail_url === item.model.thumbnail_url &&
            bounding_box === item.model.bounding_box &&
            JSON.stringify(previews) === JSON.stringify(displayedPreviews)
          )
            return item;
          changed = true;
          return { ...item, model: { ...item.model, thumbnail_url, previews, bounding_box } };
        });
        return { ...page, items };
      });
      // Returning the old data would still publish a manual page receipt.
      return changed ? { ...data, pages } : undefined;
    },
  );
}

/** A derivative arrival may fill a placeholder, never replace a browse snapshot. */
export function useLibraryThumbnails(
  models: ReadonlyArray<{ id: number; thumbnail_url: string | null; previews: ModelPreviews }>,
  presentation: LibraryBrowsePage | null,
  onAuthorityRetired: () => void,
) {
  const client = useQueryClient();
  const [mountedSession] = useState(getSessionVersion);
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const waiting = useMemo(() => waitingForThumbnails(models), [models]);
  const authorization = presentation?.authorization_revision;
  const [reads, setReads] = useState<Reads>({ current: null, queued: [] });
  const { current, queued } = reads;
  const batch = current && current.batch.authorization === authorization ? current.batch : null;
  const ids = batch?.ids ?? [];
  const query = useQuery({
    queryKey: ["models", "thumbnail-projection", authorization, ids],
    enabled: false,
    gcTime: 0,
    retry: false,
    queryFn: async ({ signal }) => {
      requireSessionVersion(mountedSession);
      return decodeProjection(await getLibraryThumbnails(ids, { signal }));
    },
  });
  const { refetch } = query;
  const active = current?.status === "pending" ? batch : null;
  const authorizationChanged =
    session !== mountedSession ||
    (query.isFetchedAfterMount && retiresAccess(query, authorization));

  if (!authorizationChanged) {
    if (!authorization && current?.status === "pending") {
      // Re-admit interrupted IDs against the next confirmed presentation.
      setReads({ current: null, queued: queueArrivals(queued, current.batch.ids) });
    } else if (authorization && !active && (queued === "window" || queued.length > 0)) {
      let next = current;
      const hasArrival =
        queued === "window" ? waiting.size > 0 : queued.some((id) => waiting.has(id));
      if (hasArrival) {
        // A genuine new arrival can recover a failed batch. A failure alone
        // never schedules a request.
        const failed = batch && current?.status === "failed" ? batch.ids : [];
        const requested = queued === "window" ? waiting : new Set([...queued, ...failed]);
        const ids = [...waiting].filter((id) => requested.has(id));
        next = { batch: { authorization, ids }, status: "pending" };
      }
      setReads({ current: next, queued: [] });
    }
  }

  // Apply the observed response before changing its query key. Even a notice
  // for the same Model can describe work that finished after the read began.
  const settle = useEffectEvent((request: Arrivals, result: ProjectionResult) => {
    if (getSessionVersion() !== mountedSession || request !== active || !authorization) return;
    if (retiresAccess(result, authorization)) {
      retirePrivateSessionScope();
      onAuthorityRetired();
      return;
    }
    if (result.isSuccess) applyThumbnails(client, result.data);
    setReads((reads) => {
      if (reads.current?.batch !== request) return reads;
      return {
        ...reads,
        current: { batch: request, status: result.isSuccess ? "settled" : "failed" },
      };
    });
  });
  useEffect(() => {
    if (!active || session !== mountedSession) return;
    let observing = true;
    void refetch({ cancelRefetch: false }).then((result) => {
      if (observing) settle(active, result);
    });
    return () => {
      observing = false;
    };
  }, [active, mountedSession, refetch, session]);
  return {
    authorizationChanged,
    error: query.error,
    refresh: (arrived: readonly number[] = [...waiting]) => {
      if (authorizationChanged || getSessionVersion() !== mountedSession) return;
      const ids = authorization ? arrived.filter((id) => waiting.has(id)) : arrived;
      if (ids.length)
        setReads((reads) => ({ ...reads, queued: queueArrivals(reads.queued, ids) }));
    },
  };
}
