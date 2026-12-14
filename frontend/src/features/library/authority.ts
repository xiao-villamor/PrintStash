import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import {
  focusManager,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { getLibraryRevision } from "@/lib/api/library-browse";
import { onAuthChange, retirePrivateSessionScope } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { subscribeEvents } from "@/lib/events";
import { subscribeImportJobCompletions } from "@/lib/task-center";
import type { LibraryAuthority, LibraryBrowsePage } from "@/types/library-browse";
import { libraryBrowseKeys } from "./browse";

// Server tokens are opaque. Only client provenance has an ordering: a lookup
// started before a mount/page receipt cannot judge the newly displayed page.
let sequence = 0;
const nextSequence = () => ++sequence;
interface ProbeReceipt {
  requestSequence: number;
  receiptSequence: number;
  sessionVersion: number;
}
export interface LibraryAuthorityObservation extends ProbeReceipt {
  authority: LibraryAuthority;
}

/** Decode the foreign revision response before treating it as authority. */
function decodeLibraryAuthority(wire: LibraryAuthority): LibraryAuthority {
  const tokens = [wire?.browse_revision, wire?.authorization_revision, wire?.geometry_revision];
  // oxlint-disable-next-line anti-slop/no-runtime-typeof -- HTTP JSON is foreign input; this decoder establishes the required nonempty opaque string tokens, without coercion or a fallback authority.
  if (!tokens.every((token) => typeof token === "string" && token.length > 0))
    throw new Error("invalid_library_authority");
  return {
    browse_revision: wire.browse_revision,
    authorization_revision: wire.authorization_revision,
    geometry_revision: wire.geometry_revision,
  };
}

/** A page names the revisions its membership depends on. Derived measurements
 * matter only to a page filtered by measured extent; any other card receives its
 * extent through the arrival read. */
function catalogChanged(authority: LibraryAuthority, page: LibraryBrowsePage): boolean {
  return (
    authority.browse_revision !== page.browse_revision ||
    (page.geometry_revision !== null && authority.geometry_revision !== page.geometry_revision)
  );
}

class BrowseReceipts {
  private receipt = 0;
  private listeners = new Set<() => void>();
  private stop: (() => void) | null = null;
  latestProbe: ProbeReceipt | null = null;
  /** What the newest completed probe observed, for the session it ran in. */
  latestAuthority: { authority: LibraryAuthority; sessionVersion: number } | null = null;
  /** The newest observation, probed or served with a next page. */
  latestObservation: LibraryAuthorityObservation | null = null;
  constructor(private client: QueryClient) {}
  /**
   * A page the server just served is itself an observation: it names the
   * global revisions of the snapshot it was read in. Record it as the newest
   * authority instead of probing again, which a scan otherwise does for every
   * next page and every prefetched folder.
   *
   * A page that becomes the presentation still gets its own probe, since its
   * mount boundary is newer than this observation. Locally published data was
   * not served and is not an observation. A page filtered without extent names
   * no geometry, so the last probed one stands until the next poll.
   */
  private observeServedPage(key: readonly unknown[]): boolean {
    const latest = this.latestAuthority;
    const sessionVersion = getSessionVersion();
    if (!latest || latest.sessionVersion !== sessionVersion) return false;
    const pages = this.client.getQueryData<InfiniteData<LibraryBrowsePage>>(key)?.pages ?? [];
    // Pages are read in order, so the last one was served last.
    const served = pages.at(-1);
    if (!served) return false;
    const authority: LibraryAuthority = {
      browse_revision: served.browse_revision,
      authorization_revision: served.authorization_revision,
      geometry_revision: served.geometry_revision ?? latest.authority.geometry_revision,
    };
    const observation: LibraryAuthorityObservation = {
      authority,
      requestSequence: nextSequence(),
      receiptSequence: this.receipt,
      sessionVersion,
    };
    this.latestProbe = observation;
    this.latestAuthority = { authority, sessionVersion };
    this.latestObservation = observation;
    this.client.setQueryData(libraryBrowseKeys.authority, observation);
    return true;
  }
  /** A page carries the server's revisions at the moment it was served. When
   * every loaded page of a query names exactly the authority the latest probe
   * observed, the receipt cannot reveal a change: no new probe is needed. */
  private confirmedByLatestProbe(key: readonly unknown[]): boolean {
    const latest = this.latestAuthority;
    if (!latest || latest.sessionVersion !== getSessionVersion()) return false;
    const pages = this.client.getQueryData<InfiniteData<LibraryBrowsePage>>(key)?.pages ?? [];
    return (
      pages.length > 0 &&
      pages.every(
        (page) =>
          !catalogChanged(latest.authority, page) &&
          page.authorization_revision === latest.authority.authorization_revision,
      )
    );
  }
  snapshot = () => this.receipt;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    if (!this.stop) {
      this.stop = this.client.getQueryCache().subscribe((event) => {
        const key = event.query.queryKey;
        if (
          event.type !== "updated" ||
          event.action.type !== "success" ||
          key[0] !== libraryBrowseKeys.all[0] ||
          key[1] !== libraryBrowseKeys.all[1]
        )
          return;
        if (this.confirmedByLatestProbe(key)) return;
        if (!event.action.manual && this.observeServedPage(key)) return;
        // Includes structurally shared responses, prefetch and confirmed mutation
        // publication. Any other receipt conservatively requires one coalesced probe.
        this.receipt = nextSequence();
        for (const notify of this.listeners) notify();
      });
    }
    return () => {
      this.listeners.delete(listener);
      if (!this.listeners.size) {
        this.stop?.();
        this.stop = null;
      }
    };
  };
}
const receipts = new WeakMap<QueryClient, BrowseReceipts>();
function browseReceipts(client: QueryClient) {
  let owner = receipts.get(client);
  if (!owner) {
    owner = new BrowseReceipts(client);
    receipts.set(client, owner);
  }
  return owner;
}

export interface LibraryAuthorityOptions {
  enabled?: boolean;
  /** Connect notifications after initial critical rendering; authority probes stay immediate. */
  eventsReady?: boolean;
  /** The browse owner replaces its page explicitly; a notice never reorders it. */
  onRefresh: () => void | Promise<void>;
  /** Called after scope retirement. Re-verify getMe/roles here; handle its failure. */
  onAuthorityRetired: () => void;
}

/**
 * Pass the first displayed server page, or null while showing placeholder data.
 * Cached page remounts get a new mount boundary even when the object is shared.
 * One Query owns foreground polling, focus, reconnect and event resync; no
 * parallel freshness cache/timer exists. authorizationChanged must suppress
 * private output during render, before the effect clears its scope and assets.
 */
export function useLibraryAuthority(
  presentation: LibraryBrowsePage | null,
  { enabled = true, eventsReady = true, onRefresh, onAuthorityRetired }: LibraryAuthorityOptions,
) {
  const client = useQueryClient();
  const owner = browseReceipts(client);
  const receiptSequence = useSyncExternalStore(owner.subscribe, owner.snapshot, owner.snapshot);
  const sessionVersion = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [mountedSession] = useState(getSessionVersion);
  const [mountSequence] = useState(nextSequence);
  const presentationSequence = useMemo(
    () => (presentation ? nextSequence() : mountSequence),
    [presentation, mountSequence],
  );
  const boundary = Math.max(mountSequence, presentationSequence);
  const active = enabled && presentation !== null && sessionVersion === mountedSession;
  const query = useQuery({
    queryKey: libraryBrowseKeys.authority,
    queryFn: async ({ signal }): Promise<LibraryAuthorityObservation> => {
      const provenance: ProbeReceipt = {
        requestSequence: nextSequence(),
        receiptSequence: owner.snapshot(),
        sessionVersion: getSessionVersion(),
      };
      owner.latestProbe = provenance;
      const authority = decodeLibraryAuthority(await getLibraryRevision({ signal }));
      // A next page served while this probe was in flight observed later state.
      const newer = owner.latestObservation;
      if (
        newer &&
        newer.sessionVersion === provenance.sessionVersion &&
        newer.requestSequence > provenance.requestSequence
      )
        return newer;
      const observation = { authority, ...provenance };
      owner.latestAuthority = { authority, sessionVersion: provenance.sessionVersion };
      owner.latestObservation = observation;
      return observation;
    },
    enabled: active,
    staleTime: Infinity,
    retry: false,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchOnReconnect: "always",
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });
  const { refetch } = query;

  useEffect(() => {
    if (!active) return;
    const probe = owner.latestProbe;
    if (
      probe &&
      probe.requestSequence > boundary &&
      probe.receiptSequence === receiptSequence &&
      probe.sessionVersion === sessionVersion
    )
      return;
    let disposed = false;
    // refetch(cancelRefetch:true) does not cancel a pending initial fetch with
    // no cached data. Explicit cancellation also covers that page-arrival race.
    void client.cancelQueries({ queryKey: libraryBrowseKeys.authority, exact: true }).then(() => {
      if (!disposed && getSessionVersion() === sessionVersion)
        void refetch({ cancelRefetch: false });
    });
    return () => {
      disposed = true;
    };
  }, [active, boundary, client, owner, receiptSequence, refetch, sessionVersion]);

  const [hasPresentation, setHasPresentation] = useState(active && eventsReady);
  if (active && eventsReady && !hasPresentation) setHasPresentation(true);
  const connectEvents = enabled && hasPresentation && sessionVersion === mountedSession;
  const activePresentation = useRef(active);
  useLayoutEffect(() => {
    activePresentation.current = active;
  }, [active]);
  useEffect(() => {
    if (!connectEvents) return;
    // Keep the session transport while the next page is loading. Reopening it
    // on every destination competes with thumbnails and repeats the resync probe.
    // Processed progress includes failures and duplicates. Use it once per
    // selection to check the revision that actually determines visibility.
    const importing = new Set<string>();
    // Reconnection can miss the final socket notice. The task center also
    // publishes terminal Jobs learned from its authenticated snapshot.
    const stopCompletions = subscribeImportJobCompletions((job) => {
      importing.delete(job.job_id);
    });
    let checkingProgress = false;
    let disposed = false;
    const checkAfterProgress = async () => {
      checkingProgress = true;
      const state = client.getQueryState(libraryBrowseKeys.authority);
      if (state && state.fetchStatus !== "idle") await refetch({ cancelRefetch: false });

      // A refetch can join a read that started before the first notice. Let
      // that read settle, then cover all notices it was too early to observe.
      checkingProgress = false;
      if (
        disposed ||
        getSessionVersion() !== sessionVersion ||
        !activePresentation.current ||
        !focusManager.isFocused()
      )
        return;
      void refetch({ cancelRefetch: false });
    };
    const unsubscribe = subscribeEvents((notice) => {
      if (notice.type === "resync") {
        if (activePresentation.current) void refetch({ cancelRefetch: false });
        return;
      }
      if (notice.type !== "job" || notice.kind !== "ingestion.archive_selection") return;
      if (notice.state !== "running") {
        importing.delete(notice.job_id);
        return;
      }
      if (
        !activePresentation.current ||
        !focusManager.isFocused() ||
        !notice.task_visible ||
        notice.progress === null ||
        !Number.isFinite(notice.progress) ||
        notice.progress <= 0 ||
        notice.progress > 100 ||
        importing.has(notice.job_id)
      )
        return;
      importing.add(notice.job_id);
      if (!checkingProgress) void checkAfterProgress();
    });
    return () => {
      disposed = true;
      stopCompletions();
      unsubscribe();
    };
  }, [client, connectEvents, refetch, sessionVersion]);

  const observation = query.data;
  const current =
    active &&
    observation &&
    observation.requestSequence > boundary &&
    observation.receiptSequence === receiptSequence &&
    observation.sessionVersion === sessionVersion;
  const authorizationMismatch = Boolean(
    current &&
    presentation &&
    observation.authority.authorization_revision !== presentation.authorization_revision,
  );
  const authorizationChanged = sessionVersion !== mountedSession || authorizationMismatch;
  const refreshRequired = Boolean(
    current &&
    presentation &&
    !authorizationChanged &&
    catalogChanged(observation.authority, presentation),
  );
  const retired = useRef<number | null>(null);
  useEffect(() => {
    if (!authorizationMismatch || !observation || retired.current === observation.requestSequence)
      return;
    retired.current = observation.requestSequence;
    retirePrivateSessionScope();
    onAuthorityRetired();
  }, [authorizationMismatch, observation, onAuthorityRetired]);

  return {
    refreshRequired,
    authorizationChanged,
    checking: active && query.isFetching,
    error: active ? query.error : null,
    authority: current ? observation.authority : null,
    recheck: () => {
      if (active && !authorizationChanged && getSessionVersion() === mountedSession)
        return refetch({ cancelRefetch: false });
    },
    refresh: () => {
      if (active && !authorizationChanged && getSessionVersion() === mountedSession)
        return onRefresh();
    },
  };
}

/** When the displayed view last settled, and how long it waits before the next. */
export interface SettleCadence {
  at: number;
  interval: number;
}

const SETTLE_MIN_MS = 4_000;
const SETTLE_MAX_MS = 32_000;
const SETTLE_FLOOR_MS = 800;

export const QUIET_CADENCE: SettleCadence = { at: 0, interval: SETTLE_MIN_MS };

/**
 * The wait before rereading a view whose catalog changed at ``now``.
 *
 * A change after a quiet period settles promptly and the next one 4 s after
 * it. A catalog that keeps changing (a scan) is then reread less and less
 * often, up to every 32 s, so the replayed pages and outliner levels do not
 * compete with the reader.
 */
export function settleDelay(cadence: SettleCadence, now: number): SettleCadence & { wait: number } {
  // Halved so the settle's doubling makes the next wait the 4 s minimum.
  const interval = now - cadence.at > cadence.interval * 2 ? SETTLE_MIN_MS / 2 : cadence.interval;
  return { at: cadence.at, interval, wait: Math.max(SETTLE_FLOOR_MS, cadence.at + interval - now) };
}

/** How long a reader must stop scrolling before a background settle runs. */
export const SETTLE_SCROLL_QUIET_MS = 1_000;

/** The further wait before settling, given when the reader last scrolled. */
export function scrollQuietWait(scrolledAt: number, now: number): number {
  return Math.max(0, scrolledAt + SETTLE_SCROLL_QUIET_MS - now);
}

/** The cadence after a settle at ``now`` that waited ``interval``. */
export function afterSettle(interval: number, now: number): SettleCadence {
  return { at: now, interval: Math.min(interval * 2, SETTLE_MAX_MS) };
}
